"""Score fixed synthetic observations with the pinned, standalone Ragas environment."""
import argparse
import asyncio
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
from statistics import mean

os.environ["RAGAS_DO_NOT_TRACK"] = "true"

from ragas import SingleTurnSample
from ragas.metrics import IDBasedContextPrecision, IDBasedContextRecall
from ragas.metrics.collections import AnswerRelevancy, Faithfulness


async def evaluate(case, actual, *, faithfulness: Faithfulness | None = None,
                   relevancy: AnswerRelevancy | None = None):
    if actual["question"] != case["question"]:
        raise ValueError(f"Input evidence mismatch for {case['id']}")
    result = actual["result"]
    answer = result.get("answer", "")
    scores = {}
    checks = [actual["status"] == "completed" and bool(answer.strip())]
    if "context_ids" in case:
        context = actual["retrieved"]
        sample = SingleTurnSample(retrieved_context_ids=[str(item["id"]) for item in context],
                                  reference_context_ids=case["context_ids"])
        scores["context_precision"] = await IDBasedContextPrecision().single_turn_ascore(sample)
        scores["context_recall"] = await IDBasedContextRecall().single_turn_ascore(sample)
        citations = result.get("citations", [])
        numbers = {str(item["n"]) for item in citations if "n" in item}
        expected_ids = set(case["citation_ids"])
        actual_ids = {str(item.get("id")) for item in citations}
        scores["citation_correctness"] = float(actual_ids == expected_ids and bool(numbers) and all(
            f"[{number}]" in answer for number in numbers))
        checks.extend([bool(scores["citation_correctness"]), *(fact in answer for fact in case["answer_contains"])])
        scores["faithfulness"] = None if faithfulness is None else (await faithfulness.ascore(
            user_input=case["question"], response=answer, retrieved_contexts=[item["text"] for item in context])).value
        scores["answer_relevancy"] = None if relevancy is None else (await relevancy.ascore(
            user_input=case["question"], response=answer)).value
    if "tools" in case:
        actual_tools = [item["name"] for item in actual["tool_events"] if item["status"] == "succeeded"]
        scores["tool_call_accuracy"] = float(actual_tools == case["tools"]
                                             and len(actual_tools) == len(actual["tool_events"]))
        decision = result.get("logistics_decision") or {}
        checks.extend([bool(scores["tool_call_accuracy"]), *(decision.get(k) == v for k, v in case["decision"].items())])
    if "interruption" in case:
        recovery = actual["recovery"]
        scores["recovery_success_rate"] = float(recovery["pause_kind"] == case["interruption"]
            and recovery["reopened"] and recovery["same_run"] and recovery["foreign_resume_status"] == 404
            and recovery["wrong_order_status"] == 409 and checks[0])
        checks.append(bool(scores["recovery_success_rate"]))
    scores["task_success_rate"] = float(all(checks))
    return {"id": case["id"], "scores": scores, "failed_metrics": [key for key, value in scores.items()
                                                                   if value is not None and value < 1]}


async def main(args):
    raw = Path(__file__).with_name("cases.json").read_bytes()
    dataset = json.loads(raw)
    cases = []
    for case in dataset["cases"]:
        actual = json.loads((args.receipts / (case["id"] + ".json")).read_text(encoding="utf-8-sig"))
        cases.append(await evaluate(case, actual))
    names = sorted({key for case in cases for key in case["scores"]})
    metrics = {}
    for name in names:
        values = [value for case in cases if (value := case["scores"].get(name)) is not None]
        metrics[name] = {"score": mean(values) if values else None, "cases_scored": len(values)}
    report = {
        "build": args.build, "dataset_sha256": hashlib.sha256(raw).hexdigest(), "ragas_version": version("ragas"),
        "semantic_metrics": "not_run_requires_judge_and_relevancy_embeddings", "metrics": metrics, "cases": cases,
    }
    if args.baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8-sig"))
        if any(baseline[key] != report[key] for key in ("dataset_sha256", "ragas_version", "semantic_metrics")):
            raise ValueError("Baseline must use the same dataset and scoring configuration")
        report["baseline_build"] = baseline["build"]
        report["delta"] = {
            name: values["score"] - baseline["metrics"][name]["score"]
            for name, values in metrics.items() if values["score"] is not None
            and baseline["metrics"][name]["score"] is not None
        }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipts", required=True, type=Path)
    parser.add_argument("--build", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--baseline", type=Path)
    asyncio.run(main(parser.parse_args()))
