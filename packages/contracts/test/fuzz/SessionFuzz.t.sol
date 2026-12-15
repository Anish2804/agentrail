// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {GuardrailsTest} from "../utils/GuardrailsTest.sol";
import {Execution} from "@openzeppelin/contracts/account/utils/draft-ERC7579Utils.sol";
import {PackedUserOperation as OzOp} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {MessageHashUtils} from "@openzeppelin/contracts/utils/cryptography/MessageHashUtils.sol";

contract SessionFuzzTest is GuardrailsTest {
    /// Validation as the account performs it (prefix stripped, msg.sender = account), with a valid agent signature
    /// over `h`, so only the policy decides.
    function _validate(bytes memory callData, bytes32 h) internal returns (uint256) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(AGENT_KEY, MessageHashUtils.toEthSignedMessageHash(h));
        OzOp memory op;
        op.sender = address(account);
        op.callData = callData;
        op.signature = abi.encodePacked(agent, r, s, v);
        vm.prank(address(account));
        return sessions.validateUserOp(op, h);
    }

    function _ok(uint256 vd) internal pure returns (bool) {
        return uint160(vd) == 0;
    }

    /// Arbitrary call data, even correctly signed, never reverts validation and never validates unless it is an
    /// executeUserOp call.
    function testFuzz_arbitraryCallData_neverReverts(bytes calldata callData, bytes32 h) public {
        uint256 vd = _validate(callData, h);
        if (_ok(vd)) assertEq(bytes4(callData[:4]), account.executeUserOp.selector);
    }

    /// Arbitrary execution payloads (single or batch) inside a canonical wrapper never revert validation.
    function testFuzz_arbitraryExecutionPayload_neverReverts(bool batch, bytes calldata payload, bytes32 h) public {
        bytes memory call = viaUserOp(abi.encodeCall(account.execute, (batch ? MODE_BATCH : MODE_SINGLE, payload)));
        _validate(call, h);
    }

    /// A valid batch with one corrupted 32-byte word never reverts validation (exercises every bounds check of the
    /// batch pre-validation against Solidity's calldata decoder).
    function testFuzz_corruptedBatch_neverReverts(uint256 wordIndex, uint256 value, bytes32 h) public {
        Execution[] memory b = new Execution[](2);
        b[0] = Execution(address(usdc), 0, abi.encodeCall(usdc.transfer, (merchant, 1)));
        b[1] = Execution(address(usdc), 0, abi.encodeCall(usdc.transfer, (merchant, 2)));
        bytes memory payload = abi.encode(b);
        uint256 words = payload.length / 32;
        uint256 k = bound(wordIndex, 0, words - 1);
        assembly ("memory-safe") {
            mstore(add(add(payload, 0x20), mul(k, 0x20)), value)
        }
        _validate(viaUserOp(abi.encodeCall(account.execute, (MODE_BATCH, payload))), h);
    }

    /// Single payment: validates iff recipient is allowlisted and amount <= maxPerTx.
    function testFuzz_singlePayment_policyExact(address to, uint256 amount, bytes32 h) public {
        uint256 vd = _validate(viaUserOp(usdcTransferCall(to, amount)), h);
        assertEq(_ok(vd), to == merchant && amount <= MAX_PER_TX);
    }

    /// Batch: validates iff every element is an allowlisted payment and the total is <= maxPerTx.
    function testFuzz_batchPayment_policyExact(uint8 n, uint256 seed, bytes32 h) public {
        n = uint8(bound(n, 1, 6));
        Execution[] memory b = new Execution[](n);
        bool allGood = true;
        uint256 total;
        for (uint256 i; i < n; ++i) {
            uint256 r = uint256(keccak256(abi.encode(seed, i)));
            address to = r % 7 == 0 ? stranger : merchant;
            uint256 amount = (r >> 8) % 3_000_000;
            if (to != merchant) allGood = false;
            total += amount;
            b[i] = Execution(address(usdc), 0, abi.encodeCall(usdc.transfer, (to, amount)));
        }
        uint256 vd = _validate(viaUserOp(abi.encodeCall(account.execute, (MODE_BATCH, abi.encode(b)))), h);
        assertEq(_ok(vd), allGood && total <= MAX_PER_TX);
    }

    /// Any signer other than the session key fails, whatever the call.
    function testFuzz_otherSigner_neverValidates(uint256 key, uint256 amount, bytes32 h) public {
        key = bound(key, 1, 1e60);
        vm.assume(key != AGENT_KEY);
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, MessageHashUtils.toEthSignedMessageHash(h));
        OzOp memory op;
        op.sender = address(account);
        op.callData = viaUserOp(usdcTransferCall(merchant, bound(amount, 0, MAX_PER_TX)));
        op.signature = abi.encodePacked(agent, r, s, v);
        vm.prank(address(account));
        assertEq(sessions.validateUserOp(op, h), 1);
    }

    /// Arbitrary ERC-1271 signatures never produce the magic value through the account.
    function testFuzz_1271_garbage_neverMagic(bytes calldata garbage, bytes32 h) public {
        vm.prank(address(usdc));
        assertEq(account.isValidSignature(h, abi.encodePacked(address(sessions), garbage)), bytes4(0xffffffff));
    }

    /// ADR-036: whatever a holder of the session key signs (any slot, amount, day, nonce choice), ERC-1271 payments
    /// settled within one UTC day never exceed dailyLimit in volume or maxTxPerDay in count.
    function testFuzz_1271_dailyBudget_neverExceeded(uint256 seed) public {
        // Time lives in a local: with via_ir a `block.timestamp` read after vm.warp may be served from an earlier read,
        // which kept the day tally from resetting at midnight (CI counterexample seed 9.604e35).
        uint256 now_ = block.timestamp;
        uint256 day = now_ / 1 days;
        uint256 volume;
        uint256 count;
        for (uint256 i; i < 24; ++i) {
            uint256 r = uint256(keccak256(abi.encode(seed, i)));
            if (r % 7 == 0) {
                // advance within the day or into the next one; reset the tally at a day change
                now_ += (r >> 8) % 6 hours;
                vm.warp(now_);
                if (now_ / 1 days != day) (day, volume, count) = (now_ / 1 days, 0, 0);
            }
            uint256 slot = (r >> 16) % (MAX_TX_PER_DAY + 3);
            uint256 value = (r >> 32) % ((r >> 40) % 2 == 0 ? DAILY_LIMIT / MAX_TX_PER_DAY + 1 : MAX_PER_TX + 1);
            uint256 nonceDay = (r >> 64) % 5 == 0 ? day + 1 : day;
            bytes32 nonce =
                (r >> 72) % 9 == 0 ? bytes32(r) : sessions.x402Nonce(address(account), agent, nonceDay, slot);
            uint256 before = usdc.balanceOf(merchant);
            _try1271(value, nonce, slot, now_);
            uint256 paid = usdc.balanceOf(merchant) - before;
            if (paid != 0) (volume, count) = (volume + paid, count + 1);
            assertLe(volume, DAILY_LIMIT, "volume");
            assertLe(count, MAX_TX_PER_DAY, "count");
        }
    }

    function _try1271(uint256 value, bytes32 nonce, uint256 slot, uint256 now_) internal {
        (uint256 va, uint256 vb) = (now_ - 1, now_ + 1 hours);
        bytes32 digest = MessageHashUtils.toTypedDataHash(
            usdc.DOMAIN_SEPARATOR(),
            keccak256(
                abi.encode(
                    usdc.TRANSFER_WITH_AUTHORIZATION_TYPEHASH(), address(account), merchant, value, va, vb, nonce
                )
            )
        );
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(AGENT_KEY, sessions.replaySafeHash(address(account), digest));
        bytes memory sig = abi.encodePacked(
            address(sessions),
            agent,
            r,
            s,
            v,
            abi.encode(address(account), merchant, value, va, vb, nonce),
            abi.encode(slot)
        );
        try usdc.transferWithAuthorization(address(account), merchant, value, va, vb, nonce, sig) {} catch {}
    }
}
