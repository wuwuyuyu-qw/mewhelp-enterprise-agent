# 政策检索排名与适用证据

按稠密向量与 BM25 分路召回，合并后重排。开发评测检查相关条款能否进入候选，还须验证最终引用是否适用于实际问题。

报告应分别标记排序指标、引用证据及失败桶。锁定语料与规则后再比较开发方案。

[`app/core/retrieval.py`](../app/core/retrieval.py) · [`app/evaluation/rag_development.py`](../app/evaluation/rag_development.py)
