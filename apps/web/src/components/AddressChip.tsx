import { shortAddress } from "../lib/format";
import { CopyButton } from "./CopyButton";

export function AddressChip({ address, label }: { address: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1">
      <span className="font-mono text-sm text-text-primary" title={address}>
        {shortAddress(address)}
      </span>
      <CopyButton text={address} label={label} />
    </span>
  );
}
