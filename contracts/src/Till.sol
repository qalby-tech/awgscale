// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {Clones} from "@openzeppelin/contracts/proxy/Clones.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {Address} from "@openzeppelin/contracts/utils/Address.sol";

/// One buyer's address. Whoever calls it, what it holds goes to the shop's wallet and nowhere else.
contract Deposit {
    using SafeERC20 for IERC20;

    address payable public immutable wallet;

    constructor(address payable wallet_) {
        wallet = wallet_;
    }

    receive() external payable {}

    /// The zero address stands for the chain's own coin.
    function sweep(IERC20 token) external {
        if (address(token) == address(0)) {
            Address.sendValue(wallet, address(this).balance);
        } else {
            token.safeTransfer(wallet, token.balanceOf(address(this)));
        }
    }
}

/// The shop's till: an address for every buyer, known before anything is deployed there.
/// No owner, no upgrade, no way to change the wallet.
contract Till {
    address payable public immutable wallet;
    address public immutable implementation;

    error NoWallet();

    constructor(address payable wallet_) {
        if (wallet_ == address(0)) revert NoWallet();
        wallet = wallet_;
        implementation = address(new Deposit(wallet_));
    }

    /// Where the buyer with this salt pays.
    function addressOf(bytes32 salt) public view returns (address) {
        return Clones.predictDeterministicAddress(implementation, salt);
    }

    /// Sends what these buyers' addresses hold to the wallet. Anyone may call and pay the fee.
    function collect(IERC20 token, bytes32[] calldata salts) external {
        for (uint256 i = 0; i < salts.length; ++i) {
            address at = addressOf(salts[i]);
            if (at.code.length == 0) Clones.cloneDeterministic(implementation, salts[i]);
            Deposit(payable(at)).sweep(token);
        }
    }
}
