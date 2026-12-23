// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {Test, console} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Deposit, Till} from "../src/Till.sol";

/// Runs against the code of the real USDT on BNB Smart Chain (test/usdt.hex, as eth_getCode gives it).
contract TillTest is Test {
    IERC20 constant USDT = IERC20(0x55d398326f99059fF775485246999027B3197955);
    address payable constant WALLET = payable(address(0xA11CE5));
    address constant STRANGER = address(0xBAD);
    Till till;

    function setUp() public {
        vm.etch(address(USDT), vm.parseBytes(vm.readFile("test/usdt.hex")));
        till = new Till(WALLET);
        vm.deal(WALLET, 0);
    }

    function salts(uint256 count, uint256 from) internal pure returns (bytes32[] memory made) {
        made = new bytes32[](count);
        for (uint256 i = 0; i < count; ++i) made[i] = keccak256(abi.encode(from + i));
    }

    function pay(address to, uint256 amount) internal {
        address buyer = address(0xB0B);
        deal(address(USDT), buyer, amount);
        vm.prank(buyer);
        assertTrue(USDT.transfer(to, amount));
    }

    function testTenBuyersPayTheSameSumAtOnce() public {
        bytes32[] memory ten = salts(10, 0);
        for (uint256 i = 0; i < 10; ++i) {
            for (uint256 j = 0; j < i; ++j) assertTrue(till.addressOf(ten[i]) != till.addressOf(ten[j]));
            pay(till.addressOf(ten[i]), 8 ether);
        }
        for (uint256 i = 0; i < 10; ++i) assertEq(USDT.balanceOf(till.addressOf(ten[i])), 8 ether);
        uint256 before = USDT.balanceOf(WALLET);
        vm.prank(STRANGER);
        till.collect(USDT, ten);
        assertEq(USDT.balanceOf(WALLET) - before, 80 ether);
        assertEq(USDT.balanceOf(STRANGER), 0);
    }

    function testAnAddressWorksAgainAfterCollecting() public {
        bytes32[] memory one = salts(1, 100);
        pay(till.addressOf(one[0]), 3 ether);
        till.collect(USDT, one);
        pay(till.addressOf(one[0]), 5 ether);
        till.collect(USDT, one);
        assertEq(USDT.balanceOf(WALLET), 8 ether);
    }

    function testAnyoneSweepingOneAddressStillPaysTheWallet() public {
        bytes32[] memory one = salts(1, 200);
        address at = till.addressOf(one[0]);
        pay(at, 3 ether);
        till.collect(USDT, one);
        pay(at, 4 ether);
        vm.prank(STRANGER);
        Deposit(payable(at)).sweep(USDT);
        assertEq(USDT.balanceOf(WALLET), 7 ether);
    }

    function testBnbSentByMistakeIsCollected() public {
        bytes32[] memory one = salts(1, 300);
        vm.deal(till.addressOf(one[0]), 1 ether);
        till.collect(IERC20(address(0)), one);
        assertEq(WALLET.balance, 1 ether);
    }

    function testAnEmptyAddressDoesNotStopTheRest() public {
        bytes32[] memory two = salts(2, 400);
        pay(till.addressOf(two[1]), 3 ether);
        till.collect(USDT, two);
        assertEq(USDT.balanceOf(WALLET), 3 ether);
    }

    /// Fees: what the whole call uses, with the 21000 of the transaction itself on top.
    function testGas() public {
        uint256 left = gasleft();
        new Till(WALLET);
        console.log("publish", left - gasleft());
        for (uint256 count = 1; count <= 100; count *= 10) {
            bytes32[] memory some = salts(count, 1000 * count);
            for (uint256 round = 0; round < 2; ++round) {
                for (uint256 i = 0; i < count; ++i) pay(till.addressOf(some[i]), 8 ether);
                left = gasleft();
                till.collect(USDT, some);
                console.log(round == 0 ? "first collect" : "next collect", count, left - gasleft());
            }
        }
    }

    function testNoWalletIsRefused() public {
        vm.expectRevert(Till.NoWallet.selector);
        new Till(payable(address(0)));
    }

    function testFuzzTheWalletGetsAll(bytes32 salt, uint96 amount) public {
        vm.assume(amount > 0);
        bytes32[] memory one = new bytes32[](1);
        one[0] = salt;
        pay(till.addressOf(salt), amount);
        till.collect(USDT, one);
        assertEq(USDT.balanceOf(WALLET), amount);
        assertEq(USDT.balanceOf(till.addressOf(salt)), 0);
    }
}
