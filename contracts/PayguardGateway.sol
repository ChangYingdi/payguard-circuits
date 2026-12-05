// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {ITapeOutFactory, ITapeOutProcessor, IERC20Minimal} from "./ITapeOut.sol";
import {TapeOutSignal} from "./TapeOutSignal.sol";

/// @title  PayguardGateway
/// @notice Pre-payment authorization for AI-agent spending, enforced by
///         TapeOut circuits on X Layer. The agent's spend policy (single
///         limit, daily limit, cooldown, counterparty category allowlist)
///         lives as NAND netlists taped out on a TapeOut Processor; this
///         gateway asks the processor BEFORE moving any funds and reverts
///         with reason bits when the policy says no.
///
/// @dev    Policy semantics are defined by circuits/policy_ref.py and proven
///         equivalent to the netlists by tests/test_equivalence.py.
///         Reason bits: 1 = single limit, 2 = daily limit, 4 = cooldown,
///         8 = category not allowed.
///
///         Denials revert (error PaymentDenied) instead of emitting an
///         event: events from a reverted call never reach the chain, so the
///         revert data is the denial channel (same lesson as ViperX).
///
///         Unlike the ViperX demo guardian, an unconfigured gateway fails
///         CLOSED: this contract moves money, so "no circuit" must mean
///         "no payment", never "pass".
contract PayguardGateway {
    // -- errors ---------------------------------------------------------------
    error NotOwner();
    error NotAgent();
    error NotConfigured();
    error NotProcessor(address processor);
    error BadCircuit(uint256 id, uint16 wantIn, uint16 wantOut);
    error ZeroAmount();
    error ZeroAddress();
    error PaymentDenied(uint8 reasons);
    error TransferFailed();

    // -- events ---------------------------------------------------------------
    event PaymentExecuted(address indexed agent, address indexed to, uint256 amount, uint8 category);
    event AgentUpdated(address indexed agent, bool enabled);
    event ProcessorUpdated(address indexed processor);
    event CircuitsUpdated(uint256 singleId, uint256 dailyId, uint256 cooldownId, uint256 categoryId, uint256 combinedId);
    event Withdrawn(address indexed to, uint256 amount, bool native);

    // -- reason bits (must match circuits/policy_ref.py) ----------------------
    uint8 internal constant REASON_SINGLE = 1;
    uint8 internal constant REASON_DAILY = 2;
    uint8 internal constant REASON_COOLDOWN = 4;
    uint8 internal constant REASON_CATEGORY = 8;

    // -- state ------------------------------------------------------------------
    address public owner;
    ITapeOutFactory public immutable factory;
    /// @notice Payout asset: address(0) = native coin (OKB), else an ERC20.
    address public immutable token;

    ITapeOutProcessor public processor;
    uint256 public singleCircuitId;
    uint256 public dailyCircuitId;
    uint256 public cooldownCircuitId;
    uint256 public categoryCircuitId;
    /// @notice Optional combined policy circuit (56 in / 5 out). When set,
    ///         authorization uses one eval instead of four.
    uint256 public combinedCircuitId;

    mapping(address agent => bool) public isAgent;
    mapping(address agent => uint256) public spentToday;
    mapping(address agent => uint256) public spendDay; // block.timestamp / 1 days
    mapping(address agent => uint256) public lastPaidAt;

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    constructor(
        address factory_,
        address token_,
        address processor_,
        uint256 singleId,
        uint256 dailyId,
        uint256 cooldownId,
        uint256 categoryId,
        uint256 combinedId
    ) {
        if (factory_ == address(0)) revert ZeroAddress();
        owner = msg.sender;
        factory = ITapeOutFactory(factory_);
        token = token_;
        if (processor_ != address(0)) {
            _setProcessor(processor_);
            _setCircuits(singleId, dailyId, cooldownId, categoryId, combinedId);
        }
    }

    // -- admin ------------------------------------------------------------------

    function transferOwnership(address newOwner) external onlyOwner {
        if (newOwner == address(0)) revert ZeroAddress();
        owner = newOwner;
    }

    function setAgent(address agent, bool enabled) external onlyOwner {
        isAgent[agent] = enabled;
        emit AgentUpdated(agent, enabled);
    }

    function setProcessor(address processor_) external onlyOwner {
        _setProcessor(processor_);
        emit ProcessorUpdated(processor_);
    }

    function setCircuits(uint256 singleId, uint256 dailyId, uint256 cooldownId, uint256 categoryId, uint256 combinedId)
        external
        onlyOwner
    {
        _setCircuits(singleId, dailyId, cooldownId, categoryId, combinedId);
    }

    /// @notice Recover float (native or ERC20) to the owner.
    function withdraw(address to, uint256 amount) external onlyOwner {
        if (to == address(0)) revert ZeroAddress();
        _transfer(to, amount);
        emit Withdrawn(to, amount, token == address(0));
    }

    receive() external payable {}

    // -- policy evaluation --------------------------------------------------------

    /// @notice Dry-run the policy for a hypothetical payment by `agent`.
    /// @return allow   true when every check passes.
    /// @return reasons bitmask of failed checks (0 when allowed).
    function quote(address agent, uint256 amount, uint8 category)
        external
        view
        returns (bool allow, uint8 reasons)
    {
        reasons = _reasons(agent, amount, category);
        return (reasons == 0, reasons);
    }

    function _reasons(address agent, uint256 amount, uint8 category) internal view returns (uint8 reasons) {
        if (address(processor) == address(0)) revert NotConfigured();

        uint256 spent = block.timestamp / 1 days == spendDay[agent] ? spentToday[agent] : 0;
        uint256 last = lastPaidAt[agent];
        uint256 secondsSince = last == 0 ? type(uint256).max : block.timestamp - last;

        if (combinedCircuitId != 0) {
            bytes memory input = TapeOutSignal.encodeCombined(amount, spent, secondsSince, category);
            bytes memory out = processor.eval(combinedCircuitId, input);
            if (out.length != 1) revert BadCircuit(combinedCircuitId, 56, 5);
            uint8 bits = uint8(out[0]);
            // outputs: [allow, failSingle, failDaily, failCooldown, failCategory]
            if (bits & 0x02 != 0) reasons |= REASON_SINGLE;
            if (bits & 0x04 != 0) reasons |= REASON_DAILY;
            if (bits & 0x08 != 0) reasons |= REASON_COOLDOWN;
            if (bits & 0x10 != 0) reasons |= REASON_CATEGORY;
            return reasons;
        }

        if (!_evalBit(singleCircuitId, TapeOutSignal.encode16(amount))) {
            reasons |= REASON_SINGLE;
        }
        if (!_evalBit(dailyCircuitId, TapeOutSignal.encodeDaily(amount, spent))) {
            reasons |= REASON_DAILY;
        }
        if (!_evalBit(cooldownCircuitId, TapeOutSignal.encode16(secondsSince))) {
            reasons |= REASON_COOLDOWN;
        }
        if (!_evalBit(categoryCircuitId, TapeOutSignal.encode(category, 8))) {
            reasons |= REASON_CATEGORY;
        }
    }

    function _evalBit(uint256 circuitId, bytes memory input) internal view returns (bool) {
        bytes memory out = processor.eval(circuitId, input);
        if (out.length != 1) revert BadCircuit(circuitId, 0, 1);
        return uint8(out[0]) & 1 == 1;
    }

    // -- payments -----------------------------------------------------------------

    /// @notice Execute a payment from the gateway float if the taped-out
    ///         policy authorizes it; reverts with PaymentDenied(reasonBits)
    ///         otherwise. The caller must be an enabled agent.
    function pay(address to, uint256 amount, uint8 category) external returns (bool) {
        if (!isAgent[msg.sender]) revert NotAgent();
        if (amount == 0) revert ZeroAmount(); // contract-level sanity; circuits allow 0
        if (to == address(0)) revert ZeroAddress();

        uint8 reasons = _reasons(msg.sender, amount, category);
        if (reasons != 0) revert PaymentDenied(reasons);

        // Effects before interaction: roll the daily window, then book the spend.
        uint256 today = block.timestamp / 1 days;
        if (spendDay[msg.sender] != today) {
            spendDay[msg.sender] = today;
            spentToday[msg.sender] = 0;
        }
        spentToday[msg.sender] += amount;
        lastPaidAt[msg.sender] = block.timestamp;

        _transfer(to, amount);
        emit PaymentExecuted(msg.sender, to, amount, category);
        return true;
    }

    function _transfer(address to, uint256 amount) internal {
        if (token == address(0)) {
            (bool ok,) = payable(to).call{value: amount}("");
            if (!ok) revert TransferFailed();
        } else {
            if (!IERC20Minimal(token).transfer(to, amount)) revert TransferFailed();
        }
    }

    // -- configuration helpers ------------------------------------------------------

    function _setProcessor(address processor_) internal {
        if (!factory.isCPU(processor_)) revert NotProcessor(processor_);
        processor = ITapeOutProcessor(processor_);
    }

    function _setCircuits(uint256 singleId, uint256 dailyId, uint256 cooldownId, uint256 categoryId, uint256 combinedId)
        internal
    {
        _checkCircuit(singleId, 16, 1);
        _checkCircuit(dailyId, 32, 1);
        _checkCircuit(cooldownId, 16, 1);
        _checkCircuit(categoryId, 8, 1);
        if (combinedId != 0) _checkCircuit(combinedId, 56, 5);
        singleCircuitId = singleId;
        dailyCircuitId = dailyId;
        cooldownCircuitId = cooldownId;
        categoryCircuitId = categoryId;
        combinedCircuitId = combinedId;
        emit CircuitsUpdated(singleId, dailyId, cooldownId, categoryId, combinedId);
    }

    function _checkCircuit(uint256 id, uint16 wantIn, uint16 wantOut) internal view {
        (uint16 nIn, uint16 nOut, uint16 nState,) = processor.circuitInfo(id);
        // Policy circuits must be combinational: eval() reverts on stateful ones.
        if (nIn != wantIn || nOut != wantOut || nState != 0) revert BadCircuit(id, wantIn, wantOut);
    }
}
