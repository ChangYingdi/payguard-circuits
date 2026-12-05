// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @notice Saturating input encoders for TapeOut circuits.
/// @dev    Adapted from ViperX (MIT), contracts/tapeout/TapeOutSignal.sol.
///         The circuit sees the low `bits` of the returned bytes, packed
///         LSB-first per TAP-02 section 5. Values saturate at the circuit's
///         all-ones input instead of wrapping: a saturated amount can never
///         sneak under a ceiling, provided the ceiling itself is below the
///         all-ones value (the generator enforces limit < 65535).
library TapeOutSignal {
    /// @notice Encode `value` into `bits` bits, saturating at 2**bits - 1.
    function encode(uint256 value, uint256 bits) internal pure returns (bytes memory out) {
        uint256 nBytes = (bits + 7) / 8;
        out = new bytes(nBytes);
        uint256 cap = bits >= 256 ? type(uint256).max : (1 << bits) - 1;
        uint256 v = value > cap ? cap : value;
        for (uint256 i = 0; i < bits; i++) {
            if ((v >> i) & 1 == 1) {
                out[i / 8] = bytes1(uint8(out[i / 8]) | uint8(1 << (i % 8)));
            }
        }
    }

    /// @notice Encode `value` as a 16-bit circuit input (2 bytes).
    function encode16(uint256 value) internal pure returns (bytes memory) {
        return encode(value, 16);
    }

    /// @notice Pack the daily circuit input: amount bits 0..15, spentToday
    ///         bits 16..31 (4 bytes total).
    function encodeDaily(uint256 amount, uint256 spentToday) internal pure returns (bytes memory) {
        return bytes.concat(encode16(amount), encode16(spentToday));
    }

    /// @notice Pack the combined policy circuit input: amount bits 0..15,
    ///         spentToday bits 16..31, secondsSinceLast bits 32..47,
    ///         category bits 48..55 (7 bytes total).
    function encodeCombined(uint256 amount, uint256 spentToday, uint256 secondsSinceLast, uint8 category)
        internal
        pure
        returns (bytes memory)
    {
        return bytes.concat(encode16(amount), encode16(spentToday), encode16(secondsSinceLast), encode(category, 8));
    }
}
