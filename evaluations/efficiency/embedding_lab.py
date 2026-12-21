#!/usr/bin/env python3
"""Compare embedding models for the multilingual corpus: accuracy, speed, memory.

Data: Belebele (FLORES-200 passages with questions, CC BY-SA 4.0). Every model
indexes the same 321 passages in each of 11 languages and answers each language's
questions (same-language) and the English questions against every language's
passages (cross-language). Scores are recall@1 and MRR of the gold passage.

    python3 embedding_lab.py fetch DATA_DIR
    docker run --rm --network none --cpus 4 -v DATA_DIR:/data:ro -v MODELS:/lab:ro \
      -v "$PWD/evaluations/efficiency:/code:ro" --entrypoint python \
      dethrottled-api:VERSION -I /code/embedding_lab.py run MODEL /data > MODEL.json

MODEL is one of the names in MODELS below; the lab models are read from /lab.
Run one model per process, so peak memory belongs to that model alone.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

LANGUAGES = ["eng_Latn", "deu_Latn", "fra_Latn", "spa_Latn", "rus_Cyrl", "arb_Arab",
             "zho_Hans", "jpn_Jpan", "kor_Hang", "tha_Thai", "zsm_Latn"]
E5_TOKENIZER = "/opt/dethrottled/models/emb-e5/tokenizer.json"
# name: (weights, tokenizer, max tokens, query prefix, passage prefix, pooling)
MODELS = {
    "e5": ("/lab/e5-fp32.onnx", E5_TOKENIZER, 512, "query: ", "passage: ", "mean"),
    "e5-int8": ("/lab/e5-int8.onnx", E5_TOKENIZER, 512, "query: ", "passage: ", "mean"),
    "e5-int8-rr": ("/lab/e5-int8-rr.onnx", E5_TOKENIZER, 512, "query: ", "passage: ", "mean"),
    "granite": ("/lab/granite-model.onnx", "/lab/granite-tokenizer.json", 512, "", "", "cls"),
    "static": ("/lab/static-model.onnx", "/lab/static-tokenizer.json", 512, "", "", "output"),
}


def fetch(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for language in LANGUAGES:
        rows = []
        for offset in range(0, 900, 100):
            url = ("https://datasets-server.huggingface.co/rows?dataset=facebook/belebele"
                   f"&config={language}&split=test&offset={offset}&length=100")
            for attempt in range(6):
                try:
                    with urllib.request.urlopen(url, timeout=60) as response:
                        rows += [r["row"] for r in json.load(response)["rows"]]
                    break
                except OSError:
                    time.sleep(4 * (attempt + 1))
            else:
                raise SystemExit(f"could not fetch {language} at offset {offset}")
        (directory / f"{language}.json").write_text(json.dumps(rows))
        print(language, len(rows))


def run(name: str, data: Path) -> dict:
    import resource

    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    weights, tokenizer, max_tokens, query_prefix, passage_prefix, pooling = MODELS[name]
    session = ort.InferenceSession(weights, providers=["CPUExecutionProvider"])
    tok = Tokenizer.from_file(tokenizer)
    tok.enable_truncation(max_length=max_tokens)
    pad = tok.token_to_id("<pad>")
    tok.enable_padding(pad_id=pad or 0, pad_token="<pad>" if pad else "[PAD]")
    inputs = {i.name for i in session.get_inputs()}
    rss_loaded = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024

    def embed(texts, prefix, batch=16):
        out = []
        for start in range(0, len(texts), batch):
            encoded = tok.encode_batch([prefix + t for t in texts[start:start + batch]])
            ids = np.array([e.ids for e in encoded], dtype=np.int64)
            mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in inputs:
                feed["token_type_ids"] = np.zeros_like(ids)
            output = session.run(None, feed)[0]
            if pooling == "mean":
                vectors = (output * mask[..., None]).sum(1) / mask.sum(1, keepdims=True)
            elif pooling == "cls":
                vectors = output[:, 0]
            else:
                vectors = output
            out.append(vectors / np.linalg.norm(vectors, axis=1, keepdims=True))
        return np.vstack(out)

    rows = {lang: json.loads((data / f"{lang}.json").read_text()) for lang in LANGUAGES}
    links = sorted(set.intersection(*[{r["link"] for r in rows[lang]} for lang in LANGUAGES]))
    index = {link: i for i, link in enumerate(links)}
    passages, seconds, chars = {}, 0.0, 0
    for lang in LANGUAGES:
        text = {r["link"]: r["flores_passage"] for r in rows[lang]}
        texts = [text[link] for link in links]
        chars += sum(map(len, texts))
        started = time.perf_counter()
        passages[lang] = embed(texts, passage_prefix)
        seconds += time.perf_counter() - started
    questions = {lang: [(r["question"], index[r["link"]]) for r in rows[lang] if r["link"] in index]
                 for lang in LANGUAGES}
    started = time.perf_counter()
    queries = {lang: embed([q for q, _ in questions[lang]], query_prefix) for lang in LANGUAGES}
    query_seconds = time.perf_counter() - started

    def score(query_vectors, passage_vectors, gold):
        similarity = query_vectors @ passage_vectors.T
        rank = (similarity > similarity[np.arange(len(gold)), gold][:, None]).sum(1)
        return float((rank == 0).mean()), float((1 / (rank + 1)).mean())

    english_gold = np.array([g for _, g in questions["eng_Latn"]])
    per_language = {}
    for lang in LANGUAGES:
        gold = np.array([g for _, g in questions[lang]])
        same = score(queries[lang], passages[lang], gold)
        cross = score(queries["eng_Latn"], passages[lang], english_gold)
        per_language[lang] = {"same_r1": round(same[0], 3), "same_mrr": round(same[1], 3),
                              "cross_r1": round(cross[0], 3), "cross_mrr": round(cross[1], 3)}
    others = [v for k, v in per_language.items() if k != "eng_Latn"]
    count = len(links) * len(LANGUAGES)
    query_count = sum(len(v) for v in questions.values())
    return {
        "model": name, "passages": count, "chars": chars, "passage_seconds": round(seconds, 2),
        "passages_per_s": round(count / seconds, 1), "queries": query_count,
        "query_ms": round(1000 * query_seconds / query_count, 2),
        "rss_loaded_mib": round(rss_loaded),
        "rss_peak_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
        "mean_same_mrr": round(
            sum(v["same_mrr"] for v in per_language.values()) / len(LANGUAGES), 3),
        "mean_cross_mrr": round(sum(v["cross_mrr"] for v in others) / len(others), 3),
        "mean_cross_r1": round(sum(v["cross_r1"] for v in others) / len(others), 3),
        "per_language": per_language,
    }


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "fetch":
        fetch(Path(sys.argv[2]))
    elif len(sys.argv) == 4 and sys.argv[1] == "run":
        print(json.dumps(run(sys.argv[2], Path(sys.argv[3]))))
    else:
        raise SystemExit(__doc__)
