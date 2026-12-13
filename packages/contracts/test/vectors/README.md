# Test vectors

| File | What | Provenance |
|---|---|---|
| `webauthn_browser.json` | 2 real WebAuthn assertions recorded from **Safari** and **Chrome** (same passkey, 32-byte challenge) | base/webauthn-sol `test/WebAuthn.t.sol` @ `619f20ab0f074fef41066ee4ab24849a913263b2`, MIT. Copied verbatim. |
| `webauthn_fixture_cases.json` | 100 WebAuthn assertions (44 with UV, 48 with high-s) produced by base/webauthn-sol's fixture tooling | `test/fixtures/assertions_fixture.json` @ same commit, MIT; sha256 of source `969b2d54246dc7e4eb2a9e95b2016029365478631726ce7919081e42843b16f6`. Converted losslessly to hex fields by `scripts/vectors/convert_webauthn_fixture.py`. |

The fixture cases are software-generated, not browser captures; the two browser vectors are the "real device" evidence.
