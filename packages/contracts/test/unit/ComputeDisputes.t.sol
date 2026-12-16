// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {ComputeMarketplace} from "../../src/compute/ComputeMarketplace.sol";
import {ComputeTest} from "../utils/ComputeTest.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {Vm} from "forge-std/Vm.sol";

/// @notice Phase 7a disputes (ADR-047): bonded challenges, M-of-N verifier attestations, slashing split,
///         false-challenge penalty, expiry.
contract ComputeDisputesTest is ComputeTest {
    uint128 internal constant COLLATERAL = PRICE * 2; // collateralBps 20_000
    uint128 internal constant FEE = PRICE / 20; // feeBps 500
    uint256 internal constant BOND = PRICE / 2; // challengeBondBps 5000, above MIN_BOND

    function submitted() internal returns (uint256 jobId) {
        jobId = createJob(PRICE);
        submit(jobId);
    }

    // ------------------------------------------------------------------ the three outcomes

    function test_dishonestProvider_isSlashed_buyerRefunded_challengerRewarded() public {
        uint256 jobId = submitted();
        uint256 c0 = usdc.balanceOf(challenger);
        uint256 liab0 = market.liabilities();
        vm.expectEmit(address(market));
        emit ComputeMarketplace.Challenged(jobId, challenger, BOND, block.timestamp + VERDICT_WINDOW);
        assertEq(challengeJob(jobId), BOND);
        assertEq(c0 - usdc.balanceOf(challenger), BOND);
        assertEq(market.liabilities(), liab0 + BOND); // bonds are owed
        assertEq(uint8(market.jobOf(jobId).status), uint8(ComputeMarketplace.Status.Challenged));
        ComputeMarketplace.Challenge memory c = market.challengeOf(jobId);
        assertEq(c.challenger, challenger);
        assertEq(c.bond, BOND);
        assertEq(c.verdictDeadline, block.timestamp + VERDICT_WINDOW);
        assertSolvent();

        uint256 stake0 = market.providerOf(provider).stake;
        uint256 fees0 = market.feesAccrued();
        vm.expectEmit(address(market));
        emit ComputeMarketplace.ActiveSet(provider, false);
        vm.expectEmit(address(market));
        emit ComputeMarketplace.ProviderSlashed(jobId, provider, COLLATERAL, COLLATERAL / 2, COLLATERAL / 2);
        vm.expectEmit(address(market));
        emit ComputeMarketplace.ChallengeResolved(jobId, false, WRONG);
        resolve(jobId, WRONG);

        ComputeMarketplace.Provider memory p = market.providerOf(provider);
        assertEq(uint8(market.jobOf(jobId).status), uint8(ComputeMarketplace.Status.Slashed));
        assertEq(p.locked, 0);
        assertEq(p.stake, stake0); // only the job's collateral is slashed
        assertFalse(p.active); // a provider proven to cheat takes no new jobs until it re-activates
        assertEq(market.slashCount(provider), 1);
        assertEq(market.claimable(buyer), PRICE);
        assertEq(market.claimable(challenger), BOND + COLLATERAL / 2);
        assertEq(market.claimable(provider), 0);
        assertEq(market.feesAccrued() - fees0, COLLATERAL / 2);
        assertSolvent();

        vm.prank(challenger);
        market.claim();
        assertEq(usdc.balanceOf(challenger), c0 + COLLATERAL / 2); // bond back plus the reward
        vm.prank(buyer);
        market.claim();
        assertSolvent();
    }

    function test_falseChallenge_forfeitsBond_jobFinalizes() public {
        uint256 jobId = submitted();
        challengeJob(jobId);
        uint256 fees0 = market.feesAccrued();
        uint256 toProvider = (BOND * 6000) / 10_000;
        vm.expectEmit(address(market));
        emit ComputeMarketplace.ChallengeResolved(jobId, true, OUTPUT);
        vm.expectEmit(address(market));
        emit ComputeMarketplace.JobFinalized(jobId, PRICE - FEE, FEE);
        resolve(jobId, OUTPUT);
        assertEq(uint8(market.jobOf(jobId).status), uint8(ComputeMarketplace.Status.Finalized));
        assertEq(market.claimable(provider), PRICE - FEE + toProvider);
        assertEq(market.claimable(challenger), 0);
        assertEq(market.feesAccrued() - fees0, FEE + BOND - toProvider);
        ComputeMarketplace.Provider memory p = market.providerOf(provider);
        assertEq(p.locked, 0);
        assertEq(p.completed, 1);
        assertTrue(p.active);
        assertEq(market.slashCount(provider), 0);
        assertSolvent();
    }

    function test_noVerdict_expiry_refundsBond_receiptStands() public {
        uint256 jobId = submitted();
        challengeJob(jobId);
        uint48 deadline = market.challengeOf(jobId).verdictDeadline;
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.VerdictWindowOpen.selector, deadline));
        market.expireChallenge(jobId);
        vm.warp(deadline + 1);
        (address[] memory vs, bytes[] memory sigs) = attest(jobId, WRONG, two());
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.VerdictWindowClosed.selector, deadline));
        market.resolveChallenge(jobId, WRONG, vs, sigs);
        vm.expectEmit(address(market));
        emit ComputeMarketplace.ChallengeExpired(jobId);
        market.expireChallenge(jobId);
        assertEq(uint8(market.jobOf(jobId).status), uint8(ComputeMarketplace.Status.Finalized));
        assertEq(market.claimable(challenger), BOND);
        assertEq(market.claimable(provider), PRICE - FEE);
        vm.expectRevert(
            abi.encodeWithSelector(ComputeMarketplace.WrongStatus.selector, jobId, ComputeMarketplace.Status.Finalized)
        );
        market.expireChallenge(jobId);
        assertSolvent();
    }

    function test_resolveAtTheDeadline_isAccepted() public {
        uint256 jobId = submitted();
        challengeJob(jobId);
        vm.warp(market.challengeOf(jobId).verdictDeadline);
        resolve(jobId, WRONG);
        assertEq(uint8(market.jobOf(jobId).status), uint8(ComputeMarketplace.Status.Slashed));
    }

    // ------------------------------------------------------------------ who may challenge, and when

    function test_challenge_onlySubmitted_withinWindow_notByProvider() public {
        uint256 jobId = createJob(PRICE);
        vm.expectRevert(
            abi.encodeWithSelector(ComputeMarketplace.WrongStatus.selector, jobId, ComputeMarketplace.Status.Created)
        );
        challengeJob(jobId);
        submit(jobId);
        vm.prank(provider);
        vm.expectRevert(ComputeMarketplace.SelfChallenge.selector);
        market.challenge(jobId);
        uint48 finalizeAfter = market.jobOf(jobId).finalizeAfter;
        vm.warp(finalizeAfter);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.ChallengeWindowClosed.selector, finalizeAfter));
        challengeJob(jobId);
    }

    function test_challengedJob_cannotBeFinalized_reclaimed_orChallengedAgain() public {
        uint256 jobId = submitted();
        challengeJob(jobId);
        vm.warp(block.timestamp + WINDOW + 1);
        bytes memory wrong = abi.encodeWithSelector(
            ComputeMarketplace.WrongStatus.selector, jobId, ComputeMarketplace.Status.Challenged
        );
        vm.expectRevert(wrong);
        market.finalize(jobId);
        vm.expectRevert(wrong);
        market.reclaim(jobId);
        vm.prank(buyer);
        vm.expectRevert(wrong);
        market.challenge(jobId);
    }

    function test_resolve_onlyChallenged() public {
        uint256 jobId = submitted();
        (address[] memory vs, bytes[] memory sigs) = attest(jobId, WRONG, two());
        vm.expectRevert(
            abi.encodeWithSelector(ComputeMarketplace.WrongStatus.selector, jobId, ComputeMarketplace.Status.Submitted)
        );
        market.resolveChallenge(jobId, WRONG, vs, sigs);
    }

    function test_pause_doesNotStopDisputes() public {
        uint256 jobId = submitted();
        vm.prank(owner);
        market.setPaused(true);
        challengeJob(jobId);
        resolve(jobId, WRONG);
        assertEq(uint8(market.jobOf(jobId).status), uint8(ComputeMarketplace.Status.Slashed));
    }

    function test_slashingAnInactiveProvider() public {
        uint256 jobId = submitted();
        vm.prank(provider);
        market.setActive(false);
        challengeJob(jobId);
        vm.recordLogs();
        resolve(jobId, WRONG);
        Vm.Log[] memory logs = vm.getRecordedLogs();
        for (uint256 i; i < logs.length; ++i) {
            assertTrue(logs[i].topics[0] != ComputeMarketplace.ActiveSet.selector); // already inactive: no event
        }
        assertEq(logs.length, 2); // ProviderSlashed + ChallengeResolved
        assertFalse(market.providerOf(provider).active);
    }

    // ------------------------------------------------------------------ bonds and funding

    function test_bond_hasAMinimum() public {
        uint256 jobId = createJob(1e5); // half the price is below MIN_BOND
        submit(jobId);
        assertEq(market.challengeBond(jobId), MIN_BOND);
        assertEq(challengeJob(jobId), MIN_BOND);
    }

    function test_bond_fundedBySameTransactionTransfer() public {
        uint256 jobId = submitted();
        vm.startPrank(challenger);
        usdc.approve(address(market), 0); // a session key cannot approve: it transfers, then challenges
        usdc.transfer(address(market), BOND);
        market.challenge(jobId);
        vm.stopPrank();
        assertEq(market.challengeOf(jobId).bond, BOND);
        assertEq(market.surplus(), 0);
        assertSolvent();
    }

    function test_bond_fundedFromCredit() public {
        uint256 jobId = submitted();
        uint256 missed = createJob(PRICE);
        vm.warp(market.jobOf(missed).deadline + 1); // jobId's challenge window is still open
        market.reclaim(missed); // the buyer now has PRICE in credit
        uint256 bal0 = usdc.balanceOf(buyer);
        vm.prank(buyer);
        market.challenge(jobId);
        assertEq(usdc.balanceOf(buyer), bal0); // no transfer: paid from credit
        assertEq(market.claimable(buyer), PRICE - BOND);
        assertSolvent();
    }

    function test_splitsAreFixedAtChallengeTime() public {
        uint256 jobId = submitted();
        challengeJob(jobId);
        ComputeMarketplace.DisputeParams memory d = defaultDispute();
        d.slashRewardBps = 0;
        vm.prank(owner);
        market.setDisputeParams(d);
        resolve(jobId, WRONG);
        assertEq(market.claimable(challenger), BOND + COLLATERAL / 2); // the old 50%
    }

    // ------------------------------------------------------------------ attestations

    function test_attestations_needMajorityQuorum() public {
        uint256 jobId = submitted();
        challengeJob(jobId);
        vm.startPrank(owner);
        market.setVerifier(makeAddr("v4"), true);
        market.setVerifier(makeAddr("v5"), true);
        vm.stopPrank();
        (address[] memory vs, bytes[] memory sigs) = attest(jobId, WRONG, two());
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.NoQuorum.selector, 2, 5));
        market.resolveChallenge(jobId, WRONG, vs, sigs);
    }

    function test_attestations_count() public {
        uint256 jobId = submitted();
        challengeJob(jobId);
        uint256[] memory one = new uint256[](1);
        (address[] memory vs, bytes[] memory sigs) = attest(jobId, WRONG, one);
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.NotEnoughAttestations.selector, 1, 2));
        market.resolveChallenge(jobId, WRONG, vs, sigs);
        (vs, sigs) = attest(jobId, WRONG, two());
        bytes[] memory short = new bytes[](1);
        short[0] = sigs[0];
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.NotEnoughAttestations.selector, 2, 2));
        market.resolveChallenge(jobId, WRONG, vs, short);
    }

    function test_attestations_mustBeAscending_noDuplicates() public {
        uint256 jobId = submitted();
        challengeJob(jobId);
        uint256[] memory idx = new uint256[](2);
        (idx[0], idx[1]) = (1, 0);
        (address[] memory vs, bytes[] memory sigs) = attest(jobId, WRONG, idx);
        vm.expectRevert(ComputeMarketplace.UnsortedVerifiers.selector);
        market.resolveChallenge(jobId, WRONG, vs, sigs);
        (idx[0], idx[1]) = (0, 0);
        (vs, sigs) = attest(jobId, WRONG, idx);
        vm.expectRevert(ComputeMarketplace.UnsortedVerifiers.selector);
        market.resolveChallenge(jobId, WRONG, vs, sigs);
    }

    function test_attestations_onlyCurrentVerifiers_notTheProvidersSigner() public {
        uint256 jobId = submitted();
        challengeJob(jobId);
        (address[] memory vs, bytes[] memory sigs) = attest(jobId, WRONG, two());
        vm.prank(owner);
        market.setVerifier(verifiers[1], false); // removed after signing: no longer counts
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.NotVerifier.selector, verifiers[1]));
        market.resolveChallenge(jobId, WRONG, vs, sigs);

        // the provider's own signer cannot attest even if it was made a verifier
        vm.startPrank(owner);
        market.setVerifier(verifiers[1], true);
        market.setVerifier(worker, true);
        market.setVerifier(makeAddr("v5"), true); // keep a majority quorum possible: 2 * 3 > 5
        vm.stopPrank();
        ComputeMarketplace.DisputeParams memory d = defaultDispute();
        d.threshold = 3;
        vm.prank(owner);
        market.setDisputeParams(d);
        bytes32 digest = market.attestationDigest(jobId, OUTPUT, WRONG);
        address[] memory three = new address[](3);
        bytes[] memory s3 = new bytes[](3);
        uint256[4] memory keys = [verifierKeys[0], verifierKeys[1], verifierKeys[2], workerKey];
        // pick verifier 0, 1 and the worker, sorted by address
        uint256[3] memory pick = [keys[0], keys[1], keys[3]];
        for (uint256 i; i < 3; ++i) {
            for (uint256 k = i + 1; k < 3; ++k) {
                if (vm.addr(pick[k]) < vm.addr(pick[i])) (pick[i], pick[k]) = (pick[k], pick[i]);
            }
        }
        for (uint256 i; i < 3; ++i) {
            three[i] = vm.addr(pick[i]);
            s3[i] = sign(pick[i], digest);
        }
        vm.expectRevert(abi.encodeWithSelector(ComputeMarketplace.NotVerifier.selector, worker));
        market.resolveChallenge(jobId, WRONG, three, s3);
    }

    function test_attestations_areBoundToJobAndReceipt() public {
        uint256 jobId = submitted();
        challengeJob(jobId);
        uint256 other = submitted();
        (address[] memory vs, bytes[] memory sigs) = attest(other, WRONG, two()); // signed for another job
        vm.expectRevert(ComputeMarketplace.InvalidSignature.selector);
        market.resolveChallenge(jobId, WRONG, vs, sigs);
        (vs, sigs) = attest(jobId, OUTPUT, two()); // signed for another verdict
        vm.expectRevert(ComputeMarketplace.InvalidSignature.selector);
        market.resolveChallenge(jobId, WRONG, vs, sigs);
        // the digest commits to the receipt's output hash too
        assertTrue(market.attestationDigest(jobId, OUTPUT, WRONG) != market.attestationDigest(jobId, WRONG, WRONG));
    }

    function test_attestationDigest_matchesEIP712() public view {
        bytes32 structHash = keccak256(abi.encode(market.ATTESTATION_TYPEHASH(), uint256(7), OUTPUT, WRONG));
        (, string memory name, string memory version, uint256 chainId, address verifying,,) = market.eip712Domain();
        bytes32 domain = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256(bytes(name)),
                keccak256(bytes(version)),
                chainId,
                verifying
            )
        );
        assertEq(
            market.attestationDigest(7, OUTPUT, WRONG), keccak256(abi.encodePacked("\x19\x01", domain, structHash))
        );
    }

    // ------------------------------------------------------------------ admin

    function test_setVerifier() public {
        assertEq(market.verifierCount(), 3);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, address(this)));
        market.setVerifier(address(1), true);
        vm.startPrank(owner);
        vm.expectRevert(ComputeMarketplace.ZeroAddress.selector);
        market.setVerifier(address(0), true);
        vm.recordLogs();
        market.setVerifier(verifiers[0], true); // already a verifier: no change, no event
        assertEq(vm.getRecordedLogs().length, 0);
        assertEq(market.verifierCount(), 3);
        vm.expectEmit(address(market));
        emit ComputeMarketplace.VerifierSet(verifiers[0], false);
        market.setVerifier(verifiers[0], false);
        vm.stopPrank();
        assertEq(market.verifierCount(), 2);
        assertFalse(market.isVerifier(verifiers[0]));
    }

    function test_setDisputeParams_bounds() public {
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, address(this)));
        market.setDisputeParams(defaultDispute());
        vm.startPrank(owner);
        ComputeMarketplace.DisputeParams memory d;
        for (uint256 i; i < 7; ++i) {
            d = defaultDispute();
            if (i == 0) d.verdictWindow = 0;
            if (i == 1) d.verdictWindow = 31 days;
            if (i == 2) d.challengeBondBps = 10_001;
            if (i == 3) d.slashRewardBps = 10_001;
            if (i == 4) d.falseChallengeRewardBps = 10_001;
            if (i == 5) d.threshold = 0;
            if (i == 6) d.minChallengeBond = 0;
            vm.expectRevert(ComputeMarketplace.InvalidParams.selector);
            market.setDisputeParams(d);
        }
        d = defaultDispute();
        d.slashRewardBps = 10_000;
        d.verdictWindow = 30 days;
        vm.expectEmit(address(market));
        emit ComputeMarketplace.DisputeParamsSet(d);
        market.setDisputeParams(d);
        vm.stopPrank();
        assertEq(market.disputeParams().slashRewardBps, 10_000);
        assertEq(market.disputeParams().verdictWindow, 30 days);
    }

    // ------------------------------------------------------------------ fuzz: every split conserves value

    function testFuzz_slash_conservesValue(uint128 price, uint16 rewardBps, uint16 bondBps) public {
        price = uint128(bound(price, 1, 50e6));
        ComputeMarketplace.DisputeParams memory d = defaultDispute();
        d.slashRewardBps = uint16(bound(rewardBps, 0, 10_000));
        d.challengeBondBps = uint16(bound(bondBps, 0, 10_000));
        vm.prank(owner);
        market.setDisputeParams(d);
        uint256 jobId = createJob(price);
        submit(jobId);
        uint256 bond = challengeJob(jobId);
        uint256 collateral = market.jobOf(jobId).collateral;
        uint256 owed0 = market.claimable(buyer) + market.claimable(challenger) + market.feesAccrued();
        resolve(jobId, WRONG);
        uint256 owed1 = market.claimable(buyer) + market.claimable(challenger) + market.feesAccrued();
        assertEq(owed1 - owed0, uint256(price) + bond + collateral);
        assertSolvent();
    }

    function testFuzz_falseChallenge_conservesValue(uint128 price, uint16 rewardBps) public {
        price = uint128(bound(price, 1, 50e6));
        ComputeMarketplace.DisputeParams memory d = defaultDispute();
        d.falseChallengeRewardBps = uint16(bound(rewardBps, 0, 10_000));
        vm.prank(owner);
        market.setDisputeParams(d);
        uint256 jobId = createJob(price);
        submit(jobId);
        uint256 bond = challengeJob(jobId);
        uint256 owed0 = market.claimable(provider) + market.claimable(challenger) + market.feesAccrued();
        resolve(jobId, OUTPUT);
        uint256 owed1 = market.claimable(provider) + market.claimable(challenger) + market.feesAccrued();
        assertEq(owed1 - owed0, uint256(price) + bond);
        assertSolvent();
    }
}
