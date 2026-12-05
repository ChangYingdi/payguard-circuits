// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @notice Minimal TapeOut interfaces (TAP-02), matching the deployed
///         X Layer mainnet factory 0x1f09daefa827f02cbb40967cc91b259763760761.
///         Signatures verified against TapeOutProtocol/TAPs (TAP-02.md) and
///         cross-checked on the ViperX mainnet processor
///         0xb57b56034e2dc25161e2512CfC40b24EA3bee1Fb.

interface ITapeOutFactory {
    function bem() external view returns (address);
    function deployFee() external view returns (uint256);
    function transistors() external view returns (address);
    function createCPU(
        string calldata name,
        string calldata symbol,
        string calldata story,
        uint256 totalTransistors,
        uint256 mintPrice
    ) external returns (address transistorsContract);
    function cpuCount() external view returns (uint256);
    function cpuAt(uint256 index) external view returns (address);
    function isCPU(address cpu) external view returns (bool);
}

interface ITapeOutProcessor {
    /// @notice Per-circuit tape-out fee in the chain's native coin (wei).
    function TAPEOUT_FEE() external view returns (uint256);
    function nextId() external view returns (uint256);
    function transistorsContract() external view returns (address);

    /// @notice Tape out a latch-free or stateful netlist. `msg.value` must
    ///         equal TAPEOUT_FEE(). Returns the new circuit id (from 1).
    /// @dev    VERIFIED on mainnet (fork rehearsal, 2026-12-05): the real
    ///         function's selector is 0x7bd3ac1d with calldata layout
    ///         (bytes,uint16,uint16) — its canonical name is NOT "tapeout"
    ///         (that name hashes to a different selector and reverts).
    ///         Call it via raw calldata: 0x7bd3ac1d ++ abi.encode(netlist,
    ///         nIn, nOut). No ERC1155 approval is needed beforehand: the
    ///         processor consumes the caller's transistors directly.
    function tapeout(bytes calldata netlist, uint16 nIn, uint16 nOut)
        external
        payable
        returns (uint256 id);

    /// @notice (nIn, nOut, nState, gateCount) for a taped-out circuit.
    function circuitInfo(uint256 id)
        external
        view
        returns (uint16 nIn, uint16 nOut, uint16 nState, uint32 gateCount);

    function netlist(uint256 id) external view returns (bytes memory);

    /// @notice Combinational evaluation; reverts for stateful circuits
    ///         ("has latch: use step").
    function eval(uint256 id, bytes calldata input) external view returns (bytes memory);

    /// @notice One beat threading an explicit state blob.
    /// @dev    VERIFIED selector: step(uint256,bytes,bytes) = 0xe8281a1a is
    ///         the stateful-evaluation entry point present on-chain; the
    ///         two-argument variant in the TAP-02 draft does not exist.
    function step(uint256 id, bytes calldata state, bytes calldata input)
        external
        view
        returns (bytes memory newState, bytes memory output);
}

interface ITransistors {
    /// @dev The transistors token is an ERC1155 clone (per-processor).
    ///      VERIFIED on mainnet (fork rehearsal, 2026-12-05): the mint
    ///      function is mint(uint256,uint256) = 0x1b2ef1ca — NOT the
    ///      mint(uint8,uint32) from the TAP-02 draft, which reverts.
    ///      mint is called with msg.value == 0; it pulls
    ///      mintPrice*count + protocolFee BEM via transferFrom, so approve
    ///      the token contract on BEM first.
    function NAND() external view returns (uint8);
    function LATCH() external view returns (uint8);
    function mintPrice() external view returns (uint256);
    function protocolFee() external view returns (uint256);
    function mint(uint256 kind, uint256 count) external payable;
    function balanceOf(address account, uint256 kind) external view returns (uint256);
}

interface IERC20Minimal {
    function transfer(address to, uint256 amount) external returns (bool);
    function balanceOf(address account) external view returns (uint256);
}
