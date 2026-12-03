"""Public error messages for failures surfaced by knowledge retrieval."""


class RetrievalFailure(RuntimeError):
    status_code = 502
    message = "知识检索失败，请稍后重试"


class VectorUnavailable(RetrievalFailure):
    status_code = 503
    message = "向量检索服务暂时不可用，请稍后重试"


class ModelUnavailable(RuntimeError):
    message = "上游模型暂时不可用,请稍后重试"
