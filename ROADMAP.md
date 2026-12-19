# Roadmap

What is planned next, in order, and what is not planned at all. There are no
dates: each step ships when its measurements and checks pass. The
[changelog](docs/CHANGELOG.md) records what has shipped.

## Near term

1. **Prebuilt images.** Publish the stack's images, including the authenticated
   REST and MCP adapters, so that starting it needs no local build.
2. **A larger comparison.** More pages, more rounds and more tools (Firecrawl's
   self-hosted core among them) than the five-page snapshot in
   [evaluations/comparison-2026-12](evaluations/comparison-2026-12/README.md),
   with raw results and failures published as before.
3. **Light measured on ARM64.** The Light memory figure was measured on AMD64.

## Not planned

- **No bypassing CAPTCHAs, paywalls or other bot protection.** A site that
  refuses a read is reported as a refusal.
- **No hosted-reader fallback.** Pages are read by this stack, not by a
  third-party reading service.
- **No required API keys.** The default stack works with no account, API key,
  model API or paid service. Optional providers stay explicit opt-ins.
