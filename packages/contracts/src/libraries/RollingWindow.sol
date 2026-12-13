// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

/// @title RollingWindow
/// @notice Exact rolling 24-hour spend ledger (a FIFO queue of (timestamp, amount) entries).
/// @dev Guarantee: after `record` succeeds at time t, the sum of all recorded amounts with timestamp in (t - 24h, t]
///      is <= limit and their count is <= maxCount. Because every recorded entry was checked this way, ANY 24-hour
///      interval contains at most `limit` (take t = the last entry inside the interval). Expired entries are pruned
///      lazily from the head; each entry is pruned exactly once, and `maxCount` bounds the queue length, so the
///      pruning cost per call is bounded by maxCount.
///      Only used in the execution phase (ERC-7562 forbids TIMESTAMP during validation).
library RollingWindow {
    uint256 internal constant WINDOW = 1 days;

    struct Entry {
        uint64 timestamp;
        uint128 amount;
    }

    struct Window {
        uint64 head;
        uint64 tail;
        uint128 sum;
        mapping(uint256 index => Entry) entries;
    }

    error WindowLimitExceeded(uint256 attempted, uint256 limit);
    error WindowCountExceeded(uint256 count, uint256 maxCount);

    /// @notice Prunes expired entries, then records `amount` at `now_` if the window stays within limits.
    /// @return newSum Sum of the window including this entry.
    function record(Window storage w, uint256 amount, uint256 limit, uint256 maxCount, uint256 now_)
        internal
        returns (uint256 newSum)
    {
        _prune(w, now_);
        newSum = uint256(w.sum) + amount;
        if (newSum > limit) revert WindowLimitExceeded(newSum, limit);
        uint256 count = uint256(w.tail - w.head) + 1;
        if (count > maxCount) revert WindowCountExceeded(count, maxCount);
        // limit is at most uint128 by construction at every call site; check anyway (no silent truncation).
        if (newSum > type(uint128).max) revert WindowLimitExceeded(newSum, type(uint128).max);
        w.entries[w.tail] = Entry(uint64(now_), uint128(amount));
        w.tail += 1;
        w.sum = uint128(newSum);
    }

    /// @notice Sum and count of unexpired entries at `now_`, without mutating storage.
    function current(Window storage w, uint256 now_) internal view returns (uint256 sum, uint256 count) {
        for (uint256 i = w.head; i < w.tail; ++i) {
            Entry storage e = w.entries[i];
            if (uint256(e.timestamp) + WINDOW > now_) {
                sum += e.amount;
                ++count;
            }
        }
    }

    function _prune(Window storage w, uint256 now_) private {
        uint64 head = w.head;
        uint64 tail = w.tail;
        uint128 sum = w.sum;
        while (head < tail) {
            Entry storage e = w.entries[head];
            if (uint256(e.timestamp) + WINDOW > now_) break;
            sum -= e.amount;
            delete w.entries[head];
            ++head;
        }
        w.head = head;
        w.sum = sum;
    }
}
