import { describe, expect, it } from "vitest";
import { gatewayHeaders } from "../src/server/gateway";

const env = { AGENTRAIL_GATEWAY_URL: "https://gw.example", AGENTRAIL_GATEWAY_KEY: "k".repeat(32) };

describe("gateway key", () => {
  it("goes to the gateway", () => {
    expect(gatewayHeaders("https://gw.example/bundler", env)).toEqual({ "x-agentrail-key": "k".repeat(32) });
  });
  it("goes nowhere else", () => {
    for (const url of [
      "https://rpc.example/v2/x",
      "http://gw.example/bundler",
      "https://gw.example.evil.test/bundler",
      "https://gw.example:8443/",
      "https://gw.example@evil.test/",
      "not a url",
    ])
      expect(gatewayHeaders(url, env)).toEqual({});
  });
  it("is not needed on this machine", () => {
    expect(gatewayHeaders("http://127.0.0.1:14337", {})).toEqual({});
  });
});
