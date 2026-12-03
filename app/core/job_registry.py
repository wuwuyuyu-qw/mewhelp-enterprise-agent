# 来源：公众号@小林coding
# 后端八股网站：xiaolincoding.com
# Agent网站：xiaolinnote.com
# 简历模版：jianli.xiaolinnote.com
"""后台管理页作业运行器:把 make 目标搬到浏览器上按,日志轮询回显,长活能停。

安全边界:只能跑 JOBS 注册表里的目标,argv 全部写死在本模块。前端只传一个 job 名,
传不进任何命令片段、参数或路径——页面有「重跑」按钮,但没有 shell。
命令一律走 make:配方是仓库里那一份,页面按的和终端敲的必须是同一条命令,不许分叉。
"""
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class JobSpec:
    name: str
    title: str
    argv: tuple[str, ...]
    needs: str                    # 前置条件,页面按钮上直接提示,免得点了才发现上游没配好
    heavy: bool = False           # 分钟级重活:页面二次确认才发起


JOBS: dict[str, JobSpec] = {
    j.name: j for j in (
        # ch03 知识库:离线建库那四步
        JobSpec("kb-preview", "材料清单与切块预览", ("make", "kb-preview"), "本地跑,不写库"),
        JobSpec("kb-build", "离线建库(文档切块 → pending)", ("make", "kb-build"), "需 mysql"),
        JobSpec("kb-mine", "对话挖知识(抽 QA → 去重 → pending)", ("make", "kb-mine"),
                "需 mysql + 聊天上游", heavy=True),
        JobSpec("kb-vectorize", "向量化(嵌入 → Milvus → 回标 done)", ("make", "kb-vectorize"),
                "需 mysql + 嵌入上游 + Milvus"),
        # 改了 data/kb/*.md 之后走这条:按(小节路径、第几块)对齐,只把正文变了的块原地改掉,
        # id 不变,再按 kb-vectorize 同 id upsert 覆盖向量。不能用 kb-reset 顶替——那会清掉飞轮写回的块
        JobSpec("kb-repatch", "补丁式重嵌(md 改动 → 原地改正文)", ("make", "kb-repatch"),
                "需 mysql;改完再按「向量化待补块」"),
        JobSpec("seed-conv", "灌历史会话种子", ("make", "seed-conv"), "需 docker mysql 容器"),
        JobSpec("kb-reset", "清库重建(清两表 + drop 集合)", ("make", "kb-reset"),
                "需 mysql + Milvus;会清空知识库", heavy=True),
        # ch04 检索质量:四策略对照评估(检索段确定性 + 生成段过 LLM 裁判)
        JobSpec("eval-rag", "RAG 评估(四策略对照)", ("make", "eval-rag"),
                "需 Milvus + 已建库 + 聊天上游,分钟级", heavy=True),
        # ch09 观测与成本:意图成本账、评估趋势、置信度阈值校准
        JobSpec("cost-report", "意图成本账", ("make", "cost-report"),
                "需 Langfuse 在跑且窗口内有 trace"),
        JobSpec("eval-flywheel", "评估流水线(落一轮趋势)", ("make", "eval-flywheel"),
                "需 mysql + Milvus + 聊天上游,分钟级", heavy=True),
        JobSpec("calibrate-confidence", "置信度阈值校准", ("make", "calibrate-confidence"),
                "需 Milvus + 已建库 + 重排上游,分钟级", heavy=True),
        # ch10 分类器
        JobSpec("ch10-golden", "黄金样例闸", ("make", "ch10-golden"), "需聊天上游"),
        JobSpec("ch10-corpus", "语料流水线", ("make", "ch10-corpus"),
                "需 mysql + 聊天上游", heavy=True),
        JobSpec("ch10-dataset", "数据集划分与增强", ("make", "ch10-dataset"),
                "需聊天上游", heavy=True),
        JobSpec("ch10-train", "全参微调训练", ("make", "ch10-train"),
                "需 ml 依赖,分钟级", heavy=True),
        JobSpec("ch10-eval", "测试集评测", ("make", "ch10-eval"), "需 ml 依赖 + 已训练权重"),
        JobSpec("ch10-export", "ONNX 导出与一致性校验", ("make", "ch10-export"),
                "需 ml 依赖 + 已训练权重", heavy=True),
        JobSpec("ch10-threshold-scan", "阈值扫描重演", ("make", "ch10-threshold-scan"),
                "需分类器服务 :8110"),
        JobSpec("classifier-up", "拉起分类器服务", ("make", "classifier-up"), "需已导出 ONNX"),
        JobSpec("classifier-down", "停止分类器服务", ("make", "classifier-down"), "—"),
        JobSpec("classify-pool", "旁路批量归类", ("make", "classify-pool"),
                "需 mysql + :8110"),
        JobSpec("classify-pool-force", "旁路批量归类(不足一批强跑)",
                ("make", "classify-pool", "FORCE=1"), "需 mysql + :8110"),
    )
}


ENABLED_JOBS = frozenset({"kb-preview", "kb-build", "kb-repatch"})


def spec_digest(name: str, *, root: Path | None = None) -> str:
    """Conservative release fingerprint: executable source, lockfile and KB inputs.

    No cache: compare the submitted release with the worker's actual files. Adding,
    removing or changing any covered file invalidates old queued runs. Images must
    mount source read-only; a digest cannot prevent a write after verification.
    """
    import hashlib
    import json
    root = root or REPO_ROOT
    spec = JOBS[name]
    paths = [root / p for p in ("Makefile", "pyproject.toml", "uv.lock")]
    for directory, pattern in (("app", "*.py"), ("scripts", "*.py"), ("data/kb", "*")):
        base = root / directory
        if not base.is_dir():
            raise ValueError(f"Missing release input: {directory}")
        paths.extend(p for p in base.rglob(pattern) if p.is_file())
    files = {}
    for path in sorted(paths):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Release inputs must not escape source root")
        files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps({"name": name, "argv": spec.argv, "version": 2, "files": files},
                                     sort_keys=True).encode()).hexdigest()
