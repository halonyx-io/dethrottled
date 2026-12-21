# Multilingual embeddings: lighter models and int8 E5

21 December 2026, dethrottled 1.14.0 candidate. Question: Full's corpus index
embeds every passage with multilingual E5-small. Is there a lighter model, or a
cheaper form of E5, that keeps its accuracy?

## Method

[embedding_lab.py](../../embedding_lab.py) indexes the 321 Belebele (FLORES-200)
passages that all 11 languages share (English, German, French, Spanish, Russian,
Arabic, Chinese, Japanese, Korean, Thai, Malay): 3,531 passages. It asks each
language's 6,911 questions against its own passages (same-language) and the English
questions against every other language's passages (cross-language), and scores the
gold passage's rank (MRR). Each model runs alone in the API image, with 4 CPUs and
no network, so its peak memory is its own. x86-64 host: Ryzen 7 5800U.

## Results (x86-64)

| Model | Same-language MRR | Cross-language MRR | Passages/s | Peak RSS |
|---|---|---|---|---|
| E5-small, fp32 (1.13) | **0.899** | **0.830** | 7.8 | 1,321 MiB |
| E5-small, int8 | 0.887 | 0.812 | 9.8 | 1,003 MiB |
| E5-small, int8, reduce-range (1.14) | 0.891 | 0.819 | 10.0 | 1,003 MiB |
| Granite Embedding 107M multilingual | 0.831 | 0.813 | 16.1 | 1,297 MiB |
| static-similarity-mrl-multilingual-v1 | 0.652 | 0.615 | 352 | 884 MiB |

Files: `e5.json`, `e5-int8.json`, `e5-int8-rr.json` (one window, in that order) and
`first-*.json` (an earlier window: fp32 E5, Granite and the static model; that E5
run overlapped a whole-stack memory test, so its speed is not comparable).

- **No lighter model keeps E5's accuracy.** Granite is twice as fast but loses 7
  points of same-language MRR; the static model is 45 times faster and far worse.
- **int8 E5 costs about 1%.** With reduce-range (which avoids int8 saturation on
  x86 CPUs without VNNI) it loses 0.008 same-language and 0.011 cross-language MRR,
  indexes 28% faster (twice as fast on ARM64) and peaks about 320 MiB lower. Plain int8 loses more on x86.

## Results (ARM64)

The same lab on an 8-core ARM64 board (Cortex-A55 ×4 and A78 ×4, 11 GiB), 4 CPUs,
fp32 then int8 in one window (`arm-e5.json`, `arm-e5-int8-rr.json`):

| Model | Same-language MRR | Cross-language MRR | Passages/s | Query | Peak RSS |
|---|---|---|---|---|---|
| E5-small, fp32 | 0.899 | 0.830 | 2.6 | 60 ms | 1,302 MiB |
| E5-small, int8, reduce-range | 0.889 | 0.817 | 5.1 | 24 ms | 984 MiB |

On ARM64 int8 roughly doubles indexing speed and makes queries 2.5 times faster,
for the same accuracy cost as on x86-64.

## The corpus's own checks, fp32 against int8

`evaluations/corpus-v2` (`model_ablation.py` development and validation sets,
`benchmark.py v2` development and held-out), run with each model on empty data
(outputs in [corpus-v2/](corpus-v2/), the large ones gzipped):

- The standard support policy behaved identically: the same recall and no hits on
  any negative question, so the 0.77 E5 floor still holds.
- Recall@5 was identical (0.963 development, 1.0 held-out), with no negative hits.
- MRR@10 moved both ways: development 0.926 to 0.859 (three English paraphrase
  questions fell from rank 1 to ranks 2, 2 and 5), held-out 0.889 to 0.944 (a Malay
  question rose from rank 3 to 1). Every answer stayed in the top five.

## Decision

1.14.0 ships E5 quantized with reduce-range ([quantize_e5.py](../../../../scripts/quantize_e5.py)).
The output was byte-identical on AMD64 and ARM64 (SHA-256 `d5686467…35cd`), which
the image build checks. Its vectors are indexed as `e5-614241f622f5-int8`, apart
from fp32 vectors. The API image is 1.42 GB instead of 1.97 GB, and Full's API used
1,064 MiB after the stack test's reads instead of 1,363 MiB (x86-64,
[2026-12-21-stack-x86_64](../2026-12-21-stack-x86_64/)).
