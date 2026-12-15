/** Minimal Prometheus text-format registry (counters, gauges, histograms with fixed buckets). No dependencies. */

type Labels = Readonly<Record<string, string>>;

const labelKey = (l: Labels): string =>
  Object.keys(l)
    .sort()
    .map((k) => `${k}="${(l[k] ?? "").replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\n/g, "\\n")}"`)
    .join(",");

interface Family {
  readonly name: string;
  readonly help: string;
  readonly type: "counter" | "gauge" | "histogram";
  render(): string[];
}

export class Counter implements Family {
  readonly type = "counter";
  private readonly values = new Map<string, number>();
  constructor(
    readonly name: string,
    readonly help: string,
  ) {}
  inc(labels: Labels = {}, by = 1): void {
    const k = labelKey(labels);
    this.values.set(k, (this.values.get(k) ?? 0) + by);
  }
  get(labels: Labels = {}): number {
    return this.values.get(labelKey(labels)) ?? 0;
  }
  render(): string[] {
    return [...this.values].map(([k, v]) => `${this.name}${k === "" ? "" : `{${k}}`} ${String(v)}`);
  }
}

export class Gauge implements Family {
  readonly type = "gauge";
  private readonly values = new Map<string, number>();
  constructor(
    readonly name: string,
    readonly help: string,
  ) {}
  set(v: number, labels: Labels = {}): void {
    this.values.set(labelKey(labels), v);
  }
  render(): string[] {
    return [...this.values].map(([k, v]) => `${this.name}${k === "" ? "" : `{${k}}`} ${String(v)}`);
  }
}

export class Histogram implements Family {
  readonly type = "histogram";
  private readonly counts: number[];
  private sum = 0;
  private count = 0;
  constructor(
    readonly name: string,
    readonly help: string,
    private readonly buckets: readonly number[],
  ) {
    this.counts = buckets.map(() => 0);
  }
  observe(v: number): void {
    this.sum += v;
    this.count++;
    this.buckets.forEach((b, i) => {
      if (v <= b) this.counts[i] = (this.counts[i] ?? 0) + 1;
    });
  }
  render(): string[] {
    return [
      ...this.buckets.map((b, i) => `${this.name}_bucket{le="${String(b)}"} ${String(this.counts[i] ?? 0)}`),
      `${this.name}_bucket{le="+Inf"} ${String(this.count)}`,
      `${this.name}_sum ${String(this.sum)}`,
      `${this.name}_count ${String(this.count)}`,
    ];
  }
}

export class Registry {
  private readonly families: Family[] = [];
  counter(name: string, help: string): Counter {
    return this.add(new Counter(name, help));
  }
  gauge(name: string, help: string): Gauge {
    return this.add(new Gauge(name, help));
  }
  histogram(name: string, help: string, buckets: readonly number[]): Histogram {
    return this.add(new Histogram(name, help, buckets));
  }
  private add<T extends Family>(f: T): T {
    this.families.push(f);
    return f;
  }
  render(): string {
    return (
      this.families
        .flatMap((f) => [`# HELP ${f.name} ${f.help}`, `# TYPE ${f.name} ${f.type}`, ...f.render()])
        .join("\n") + "\n"
    );
  }
}
