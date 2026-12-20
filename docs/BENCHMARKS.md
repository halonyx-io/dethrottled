# Benchmarks and installation evidence

How dethrottled compares with other free tools, read by read and inside an agent,
is in the [comparison scorecard](COMPARISON.md) (1.12.0). Where a read spends its
time, and what 1.12.0 made faster without making any result worse, is in the
[speed report](../evaluations/speed-2026-12/README.md). [Evidence](EVIDENCE.md)
lists every dated evaluation.

## Installation and two devices

The most recent two-device measurement is the
[1.4.0 report](../evaluations/install-showcase/results/2026-11-04/REPORT.md). It
compares the complete default stack on an ARM64 edge device and an x86_64 mini PC.
It includes fresh Python/wheel installation, worker lifecycle, controlled facts,
live search/fetch/research, resource use and separate optional inference tests.

<picture>
  <img src="assets/live-outcomes.svg" alt="Live read outcomes">
</picture>

<picture>
  <img src="assets/resources.svg" alt="Measured default resources">
</picture>

The figures come from 1.4.0; later releases changed the services, so read them
as that release's measurement. Read the report’s method before comparing devices: public sites change, host
services remain active, and cached responses differ from fresh acquisition.
HTTP success, engine quality labels and verified retained facts are separate.
Numerical figures are generated from retained JSON, with failed cases included.

- [1.4.0 report and raw evidence](../evaluations/install-showcase/results/2026-11-04/REPORT.md)
- [Installation and release verification](../evaluations/install-showcase/results/2026-11-04/PUBLICATION.md)
- [Reproducible protocol](../evaluations/install-showcase/README.md)
- [Tested requirements and profiles](REQUIREMENTS.md)
- [Historical 4 October comparison](BENCHMARKS-2026-10-04.md)
- [Other dated evaluations](EVIDENCE.md)
