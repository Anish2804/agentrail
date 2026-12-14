// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AgentPaymaster} from "../../src/paymaster/AgentPaymaster.sol";
import {GuardrailsTest} from "./GuardrailsTest.sol";
import {
    IEntryPoint as IOzEntryPoint,
    PackedUserOperation as OzOp
} from "@openzeppelin/contracts/interfaces/IERC4337.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IEntryPoint as IEntryPointV07} from "account-abstraction/interfaces/IEntryPoint.sol";
import {PackedUserOperation} from "account-abstraction/interfaces/PackedUserOperation.sol";

/// @notice Phase 3 fixture: the Phase 2 account (passkey owner, session key, spend guard) plus an AgentPaymaster with
///         a sponsor signer, a 10 ETH deposit and a stake. Ops are built, sponsored (paymasterAndData signed by the
///         sponsor key over the EIP-712 sponsorship), then signed by the account key, in that order: the account
///         signature covers paymasterAndData through the userOpHash.
abstract contract PaymasterTest is GuardrailsTest {
    uint256 internal constant SPONSOR_KEY = 0x5B0B5;
    uint128 internal constant PM_VERIFICATION_GAS = 150_000;
    uint128 internal constant PM_POSTOP_GAS = 80_000;
    uint128 internal constant MAX_COST_PER_OP = 0.05 ether;
    uint128 internal constant MIN_PRICE = 100e6; // 100 USDC per ETH
    uint32 internal constant POSTOP_OVERHEAD = 45_000;
    uint32 internal constant MIN_POSTOP_GAS = 60_000;
    uint256 internal constant PRICE = 3000e6; // 3000 USDC per ETH
    uint48 internal constant TTL = 1 hours;

    AgentPaymaster internal pm;
    address internal sponsor;
    address internal pmOwner;

    struct Sponsorship {
        AgentPaymaster.Mode mode;
        uint256 price;
        uint48 validAfter;
        uint48 validUntil;
        uint128 verificationGas;
        uint128 postOpGas;
        uint256 signerKey;
    }

    function setUp() public virtual override {
        super.setUp();
        sponsor = vm.addr(SPONSOR_KEY);
        pmOwner = makeAddr("pmOwner");
        pm = deployPaymaster(sponsor);
        vm.label(address(pm), "AgentPaymaster");
        vm.deal(pmOwner, 100 ether);
        vm.startPrank(pmOwner);
        pm.deposit{value: 10 ether}();
        pm.addStake{value: 1 ether}(1 days);
        vm.stopPrank();
    }

    function defaultPmConfig() internal pure returns (AgentPaymaster.Config memory) {
        return AgentPaymaster.Config({
            maxCostPerOp: MAX_COST_PER_OP,
            minTokenPerNative: MIN_PRICE,
            postOpOverheadGas: POSTOP_OVERHEAD,
            minPostOpGas: MIN_POSTOP_GAS
        });
    }

    function deployPaymaster(address signer_) internal returns (AgentPaymaster) {
        return
            new AgentPaymaster(IOzEntryPoint(address(ep)), IERC20(address(usdc)), pmOwner, signer_, defaultPmConfig());
    }

    // ------------------------------------------------------------------ sponsorship builders

    function sponsored() internal view returns (Sponsorship memory) {
        return Sponsorship(
            AgentPaymaster.Mode.Sponsored,
            0,
            0,
            uint48(block.timestamp + TTL),
            PM_VERIFICATION_GAS,
            PM_POSTOP_GAS,
            SPONSOR_KEY
        );
    }

    function inToken() internal view returns (Sponsorship memory s) {
        s = sponsored();
        s.mode = AgentPaymaster.Mode.Token;
        s.price = PRICE;
    }

    function toOz(PackedUserOperation memory op) internal pure returns (OzOp memory) {
        return abi.decode(abi.encode(op), (OzOp));
    }

    /// @dev paymasterAndData without the signature (static fields + mode data).
    function unsignedPmData(AgentPaymaster p, Sponsorship memory s) internal pure returns (bytes memory) {
        bytes memory head =
            abi.encodePacked(address(p), s.verificationGas, s.postOpGas, uint8(s.mode), s.validUntil, s.validAfter);
        return s.mode == AgentPaymaster.Mode.Token ? abi.encodePacked(head, s.price) : head;
    }

    function sponsorWith(AgentPaymaster p, PackedUserOperation memory op, Sponsorship memory s)
        internal
        view
        returns (PackedUserOperation memory)
    {
        op.paymasterAndData = unsignedPmData(p, s);
        bytes32 digest = p.getHash(toOz(op), s.mode, s.price, s.validAfter, s.validUntil);
        (uint8 v, bytes32 r, bytes32 sg) = vm.sign(s.signerKey, digest);
        op.paymasterAndData = abi.encodePacked(op.paymasterAndData, r, sg, v);
        return op;
    }

    function sponsor_(PackedUserOperation memory op, Sponsorship memory s)
        internal
        view
        returns (PackedUserOperation memory)
    {
        return sponsorWith(pm, op, s);
    }

    /// @dev Owner (passkey) op, sponsored as `s`.
    function sponsoredOwnerOp(bytes memory callData, Sponsorship memory s)
        internal
        view
        returns (PackedUserOperation memory)
    {
        return signWithPasskey(sponsor_(buildOp(address(account), callData), s), OWNER_KEY);
    }

    /// @dev Agent (session key) op, sponsored as `s`.
    function sponsoredSessionOp(bytes memory executeCall, Sponsorship memory s)
        internal
        view
        returns (PackedUserOperation memory)
    {
        return signSession(sponsor_(buildOp(address(account), viaUserOp(executeCall)), s), AGENT_KEY);
    }

    function sponsoredPay(address to, uint256 amount, Sponsorship memory s)
        internal
        view
        returns (PackedUserOperation memory)
    {
        return sponsoredSessionOp(usdcTransferCall(to, amount), s);
    }

    /// @dev Owner op approving the paymaster to pull `amount` USDC for gas (the on-chain cap on gas paid in USDC).
    function approvePaymaster(uint256 amount) internal {
        require(
            handleOk(ownerOp(singleExec(address(usdc), 0, abi.encodeCall(usdc.approve, (address(pm), amount))))),
            "approve"
        );
    }

    function expectRevertOp(string memory reason, bytes memory inner) internal {
        vm.expectRevert(abi.encodeWithSelector(IEntryPointV07.FailedOpWithRevert.selector, 0, reason, inner));
    }

    function submitExpectRevert(PackedUserOperation memory op, bytes memory inner) internal {
        expectRevertOp("AA33 reverted", inner);
        handle(op);
    }
}
