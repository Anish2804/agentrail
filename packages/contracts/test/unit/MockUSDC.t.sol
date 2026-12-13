// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {MockUSDC} from "../../src/mocks/MockUSDC.sol";
import {AgentRailTest} from "../utils/AgentRailTest.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";

contract MockUSDCTest is AgentRailTest {
    uint256 internal alicePk = 0xA11CE;
    address internal alice;
    address internal bob = makeAddr("bob");

    function setUp() public override {
        super.setUp();
        alice = vm.addr(alicePk);
        usdc.mint(alice, 100 * USDC_1);
        usdc.mint(address(account), 100 * USDC_1);
        vm.warp(1_700_000_000);
    }

    function _digest(bytes32 typeHash, address from, address to, uint256 value, uint256 a, uint256 b, bytes32 nonce)
        internal
        view
        returns (bytes32)
    {
        bytes32 structHash = keccak256(abi.encode(typeHash, from, to, value, a, b, nonce));
        return keccak256(abi.encodePacked("\x19\x01", usdc.DOMAIN_SEPARATOR(), structHash));
    }

    function test_metadata_matchesBaseSepoliaUsdcDomain() public view {
        assertEq(usdc.decimals(), 6);
        assertEq(usdc.name(), "USDC");
        assertEq(usdc.version(), "2");
        bytes32 expected = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256("USDC"),
                keccak256("2"),
                block.chainid,
                address(usdc)
            )
        );
        assertEq(usdc.DOMAIN_SEPARATOR(), expected);
        assertEq(
            usdc.TRANSFER_WITH_AUTHORIZATION_TYPEHASH(),
            keccak256(
                "TransferWithAuthorization(address from,address to,uint256 value,uint256 validAfter,uint256 validBefore,bytes32 nonce)"
            )
        );
        assertEq(
            usdc.RECEIVE_WITH_AUTHORIZATION_TYPEHASH(),
            keccak256(
                "ReceiveWithAuthorization(address from,address to,uint256 value,uint256 validAfter,uint256 validBefore,bytes32 nonce)"
            )
        );
        assertEq(
            usdc.CANCEL_AUTHORIZATION_TYPEHASH(), keccak256("CancelAuthorization(address authorizer,bytes32 nonce)")
        );
    }

    function test_mint_onlyOwner() public {
        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, bob));
        usdc.mint(bob, 1);
    }

    function test_transferWithAuthorization_eoa_vrs_and_bytes() public {
        bytes32 typeHash = usdc.TRANSFER_WITH_AUTHORIZATION_TYPEHASH();
        (uint8 v, bytes32 r, bytes32 s) =
            vm.sign(alicePk, _digest(typeHash, alice, bob, USDC_1, 0, block.timestamp + 60, bytes32("n1")));
        vm.expectEmit(true, true, false, false, address(usdc));
        emit MockUSDC.AuthorizationUsed(alice, bytes32("n1"));
        usdc.transferWithAuthorization(alice, bob, USDC_1, 0, block.timestamp + 60, bytes32("n1"), v, r, s);
        assertTrue(usdc.authorizationState(alice, bytes32("n1")));

        (v, r, s) = vm.sign(alicePk, _digest(typeHash, alice, bob, 2 * USDC_1, 0, block.timestamp + 60, bytes32("n2")));
        usdc.transferWithAuthorization(
            alice, bob, 2 * USDC_1, 0, block.timestamp + 60, bytes32("n2"), abi.encodePacked(r, s, v)
        );
        assertEq(usdc.balanceOf(bob), 3 * USDC_1);
    }

    /// @notice The x402 path for smart accounts: ERC-3009 bytes variant validated through ERC-1271.
    function test_transferWithAuthorization_smartAccount_viaErc1271() public {
        bytes32 nonce = keccak256("x402-1");
        bytes32 digest = _digest(
            usdc.TRANSFER_WITH_AUTHORIZATION_TYPEHASH(),
            address(account),
            bob,
            5 * USDC_1,
            0,
            block.timestamp + 60,
            nonce
        );
        bytes memory sig = abi.encodePacked(
            address(passkey), webauthnSign(OWNER_KEY, passkey.replaySafeHash(address(account), digest), FLAGS_UP_UV)
        );
        usdc.transferWithAuthorization(address(account), bob, 5 * USDC_1, 0, block.timestamp + 60, nonce, sig);
        assertEq(usdc.balanceOf(bob), 5 * USDC_1);
    }

    function test_smartAccount_pausedAccount_cannotPayViaErc1271() public {
        vm.prank(address(ep));
        account.setPaused(true);
        bytes32 nonce = keccak256("x402-2");
        bytes32 digest = _digest(
            usdc.TRANSFER_WITH_AUTHORIZATION_TYPEHASH(), address(account), bob, USDC_1, 0, block.timestamp + 60, nonce
        );
        bytes memory sig = abi.encodePacked(
            address(passkey), webauthnSign(OWNER_KEY, passkey.replaySafeHash(address(account), digest), FLAGS_UP_UV)
        );
        vm.expectRevert(MockUSDC.InvalidSignature.selector);
        usdc.transferWithAuthorization(address(account), bob, USDC_1, 0, block.timestamp + 60, nonce, sig);
    }

    function test_authorization_timeWindow_replay_andBadSig() public {
        bytes32 th = usdc.TRANSFER_WITH_AUTHORIZATION_TYPEHASH();
        uint256 t = block.timestamp;
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(alicePk, _digest(th, alice, bob, 1, t, t + 60, bytes32("a")));
        vm.expectRevert(MockUSDC.AuthorizationNotYetValid.selector);
        usdc.transferWithAuthorization(alice, bob, 1, t, t + 60, bytes32("a"), v, r, s);

        (v, r, s) = vm.sign(alicePk, _digest(th, alice, bob, 1, 0, t, bytes32("b")));
        vm.expectRevert(MockUSDC.AuthorizationExpired.selector);
        usdc.transferWithAuthorization(alice, bob, 1, 0, t, bytes32("b"), v, r, s);

        (v, r, s) = vm.sign(alicePk, _digest(th, alice, bob, 1, 0, t + 60, bytes32("c")));
        usdc.transferWithAuthorization(alice, bob, 1, 0, t + 60, bytes32("c"), v, r, s);
        vm.expectRevert(MockUSDC.AuthorizationAlreadyUsed.selector);
        usdc.transferWithAuthorization(alice, bob, 1, 0, t + 60, bytes32("c"), v, r, s);

        // signature for a different amount
        (v, r, s) = vm.sign(alicePk, _digest(th, alice, bob, 1, 0, t + 60, bytes32("d")));
        vm.expectRevert(MockUSDC.InvalidSignature.selector);
        usdc.transferWithAuthorization(alice, bob, 2, 0, t + 60, bytes32("d"), v, r, s);
    }

    function test_receiveWithAuthorization_requiresPayeeCaller() public {
        bytes32 th = usdc.RECEIVE_WITH_AUTHORIZATION_TYPEHASH();
        uint256 t = block.timestamp;
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(alicePk, _digest(th, alice, bob, 1, 0, t + 60, bytes32("r")));
        vm.expectRevert(MockUSDC.CallerMustBePayee.selector);
        usdc.receiveWithAuthorization(alice, bob, 1, 0, t + 60, bytes32("r"), v, r, s);
        vm.expectRevert(MockUSDC.CallerMustBePayee.selector);
        usdc.receiveWithAuthorization(alice, bob, 1, 0, t + 60, bytes32("r"), abi.encodePacked(r, s, v));
        vm.prank(bob);
        usdc.receiveWithAuthorization(alice, bob, 1, 0, t + 60, bytes32("r"), v, r, s);
        (v, r, s) = vm.sign(alicePk, _digest(th, alice, bob, 1, 0, t + 60, bytes32("r2")));
        vm.prank(bob);
        usdc.receiveWithAuthorization(alice, bob, 1, 0, t + 60, bytes32("r2"), abi.encodePacked(r, s, v));
        assertEq(usdc.balanceOf(bob), 2);
    }

    function test_cancelAuthorization() public {
        bytes32 cancelDigest = keccak256(
            abi.encodePacked(
                "\x19\x01",
                usdc.DOMAIN_SEPARATOR(),
                keccak256(abi.encode(usdc.CANCEL_AUTHORIZATION_TYPEHASH(), alice, bytes32("x")))
            )
        );
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(alicePk, cancelDigest);
        vm.expectRevert(MockUSDC.InvalidSignature.selector);
        usdc.cancelAuthorization(bob, bytes32("x"), v, r, s);
        vm.expectEmit(true, true, false, false, address(usdc));
        emit MockUSDC.AuthorizationCanceled(alice, bytes32("x"));
        usdc.cancelAuthorization(alice, bytes32("x"), v, r, s);
        vm.expectRevert(MockUSDC.AuthorizationAlreadyUsed.selector);
        usdc.cancelAuthorization(alice, bytes32("x"), abi.encodePacked(r, s, v));

        // canceled nonce cannot be used for a transfer
        (v, r, s) = vm.sign(
            alicePk,
            _digest(usdc.TRANSFER_WITH_AUTHORIZATION_TYPEHASH(), alice, bob, 1, 0, block.timestamp + 9, bytes32("x"))
        );
        vm.expectRevert(MockUSDC.AuthorizationAlreadyUsed.selector);
        usdc.transferWithAuthorization(alice, bob, 1, 0, block.timestamp + 9, bytes32("x"), v, r, s);
    }
}
