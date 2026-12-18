# Internet Archive first-capture dates at the capped rate: 27 Nov 2026

**Question.** 1.10.0 built first-capture date leads from the Archive's CDX API
and left them off, because about 100 lookups four at a time got the test host's address
refused. The code caps lookups at 20 a minute (the `wayback` client library's
figure for the servers' hard limit). Lumina's 1.10.1 review asked for them to be
switched on. Is 20 a minute safe from this address?

**Protocol.** `evaluations/wayback-rate/measure.py` from the AMD64 test host: 40 article and
documentation URLs, one lookup at a time, 3 s apart (20 a minute), stopping at
the first refusal. Raw rows: `results.json`.

**Result.** No.

| | |
|---|---|
| Lookups made | 21 |
| Answered (HTTP 200) | 19 |
| With a first capture | 16 of 19 |
| Per lookup | median 2.4 s, slowest 6.7 s |
| Refused | lookup 21: connection refused by web.archive.org |

One lookup was a 403 for that URL (the Guardian page), not a refusal of the
address. After the 20th lookup in about a minute the Archive refused the
connection, and was still refusing a minute later.

**Decision.** Archive dates stay off by default. The leads are good when they
come (16 of 19), but a rate that is refused within one minute from one address
is not one to ship on by default; the hour's rest after a refusal keeps an
operator who turns it on from making it worse. This address may also have been
on a lower allowance after the 26 Nov block, so 20 a minute is not proven unsafe
for a fresh address, only for this one.
