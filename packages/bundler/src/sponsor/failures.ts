import type { Address, Hex, PublicClient } from "viem";
import { entryPoint07Abi } from "viem/account-abstraction";
import type { SponsorStore } from "./store.js";

/** Public Base Sepolia RPCs answer eth_getLogs for at most 200 blocks. */
const CHUNK = 200n;
/** How far to look back without a usable cursor: more than an hour of Base blocks (the default cooldown). */
const LOOKBACK = 2_000n;
/** Read again each time, so an event that a reorg moved is still found. */
const OVERLAP = 5n;

/**
 * Finds our sponsored ops that failed in execution (T10 residual) and reports each sender. Its position is stored, so
 * failures that were mined while the sponsor was down are found after the restart. Reporting one twice is harmless.
 */
export class FailureWatch {
  constructor(
    private readonly client: PublicClient,
    private readonly store: SponsorStore,
    private readonly at: { readonly entryPoint: Address; readonly paymaster: Address },
    private readonly onFailure: (sender: Address, blockTime: number, userOpHash: Hex) => Promise<void>,
  ) {}

  async poll(): Promise<void> {
    const head = await this.client.getBlockNumber({ cacheTime: 0 });
    const cursor = await this.store.cursor();
    const oldest = head > LOOKBACK ? head - LOOKBACK : 0n;
    // a cursor ahead of the chain belongs to a chain that was reset
    let from = cursor === undefined || cursor > head ? oldest : cursor > OVERLAP ? cursor - OVERLAP : 0n;
    if (from < oldest) from = oldest;
    while (from <= head) {
      const to = from + CHUNK - 1n < head ? from + CHUNK - 1n : head;
      const logs = await this.client.getContractEvents({
        address: this.at.entryPoint,
        abi: entryPoint07Abi,
        eventName: "UserOperationEvent",
        args: { paymaster: this.at.paymaster },
        fromBlock: from,
        toBlock: to,
        strict: true,
      });
      for (const l of logs) {
        if (l.args.success) continue;
        const block = await this.client.getBlock({ blockNumber: l.blockNumber });
        await this.onFailure(l.args.sender, Number(block.timestamp), l.args.userOpHash);
      }
      await this.store.setCursor(to);
      from = to + 1n;
    }
  }
}
