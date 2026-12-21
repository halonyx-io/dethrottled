# Roadmap

What is planned next, in order, and what is not planned at all. There are no
dates: each step ships when its measurements and checks pass. The
[changelog](docs/CHANGELOG.md) records what has shipped.

## Near term

1. **The comparison repeated.** The [1.12.0 read benchmark](docs/COMPARISON.md)
   is one host, one network and one window; a rerun on the current version and a
   second host would show how much of it holds. The 1.14.0
   [agent legwork rounds](evaluations/agent-legwork-2026-12/README.md) used one or
   two runs per task; more runs would narrow their run-to-run spread.

## Not planned

- **No bypassing CAPTCHAs, paywalls or other bot protection.** A site that
  refuses a read is reported as a refusal.
- **No hosted-reader fallback.** Pages are read by this stack, not by a
  third-party reading service.
- **No required API keys.** The default stack works with no account, API key,
  model API or paid service. Optional providers stay explicit opt-ins.
