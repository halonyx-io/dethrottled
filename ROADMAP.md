# Roadmap

What is planned next, in order, and what is not planned at all. There are no
dates: each step ships when its measurements and checks pass. The
[changelog](docs/CHANGELOG.md) records what has shipped.

## Near term

1. **Light measured on ARM64.** The Light memory figure was measured on AMD64.
2. **The 1.11 MCP tool names go.** The `legacy` tool profile, which serves the
   21 tool names of 1.11 beside the ten of 1.12, is removed in 1.13.
3. **The comparison repeated.** The [1.12.0 scorecard](docs/COMPARISON.md) is
   one host, one network and one window; a second host and a repeat of the
   agent comparison with more runs per task would show how much of it holds.

## Not planned

- **No bypassing CAPTCHAs, paywalls or other bot protection.** A site that
  refuses a read is reported as a refusal.
- **No hosted-reader fallback.** Pages are read by this stack, not by a
  third-party reading service.
- **No required API keys.** The default stack works with no account, API key,
  model API or paid service. Optional providers stay explicit opt-ins.
