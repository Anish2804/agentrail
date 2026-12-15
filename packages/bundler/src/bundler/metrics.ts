import { Registry, type Counter, type Gauge, type Histogram } from "../common/metrics.js";

export interface BundlerMetrics {
  readonly registry: Registry;
  readonly rpcRequests: Counter;
  readonly opsReceived: Counter;
  readonly opsRejected: Counter;
  readonly opsDropped: Counter;
  readonly opsIncluded: Counter;
  readonly bundlesSent: Counter;
  readonly bundleReplacements: Counter;
  readonly bundleGasUsed: Histogram;
  readonly validationSeconds: Histogram;
  readonly mempoolSize: Gauge;
}

export function createBundlerMetrics(): BundlerMetrics {
  const r = new Registry();
  return {
    registry: r,
    rpcRequests: r.counter("agentrail_bundler_rpc_requests_total", "JSON-RPC requests by method"),
    opsReceived: r.counter("agentrail_bundler_userops_received_total", "eth_sendUserOperation calls"),
    opsRejected: r.counter(
      "agentrail_bundler_userops_rejected_total",
      "user operations rejected, by error code",
    ),
    opsDropped: r.counter("agentrail_bundler_userops_dropped_total", "mempool ops dropped before inclusion"),
    opsIncluded: r.counter("agentrail_bundler_userops_included_total", "user operations included on-chain"),
    bundlesSent: r.counter("agentrail_bundler_bundles_total", "handleOps transactions mined, by status"),
    bundleReplacements: r.counter("agentrail_bundler_bundle_replacements_total", "same-nonce fee bumps"),
    bundleGasUsed: r.histogram(
      "agentrail_bundler_bundle_gas_used",
      "gas used per bundle",
      [100_000, 250_000, 500_000, 1_000_000, 2_500_000, 5_000_000],
    ),
    validationSeconds: r.histogram(
      "agentrail_bundler_validation_seconds",
      "eth_sendUserOperation validation time",
      [0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5],
    ),
    mempoolSize: r.gauge("agentrail_bundler_mempool_size", "user operations in the mempool"),
  };
}
