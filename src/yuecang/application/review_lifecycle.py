"""Read the delivery task alongside its frozen HTTP review request."""

from yuecang.jobs import review_response_unknown
from yuecang.storage.project import DomainError

REVIEW_JOB_JOIN = """LEFT JOIN jobs j ON q.provider='http' AND j.id=(
    SELECT id FROM jobs WHERE kind='review' AND json_extract(payload,'$.request_id')=q.id
    ORDER BY created DESC,id DESC LIMIT 1
)"""


def effective_status(request_status, provider, job_state):
    if provider != "http" or request_status == "completed":
        return request_status
    return job_state or (request_status if request_status != "ready" else "unqueued")


def review_job(db, request_id):
    return db.execute(f"""SELECT j.id,j.state,j.error FROM review_requests q
        {REVIEW_JOB_JOIN} WHERE q.id=? AND j.id IS NOT NULL""", (request_id,)).fetchone()


def require_recovery_job(db, request_id):
    job = review_job(db, request_id)
    if not review_response_unknown(job):
        raise DomainError("review_delivery", "模型审阅仅可在调用结果待核实后导入已取得的响应", 409)
    return job


def request_detail(review, request_id):
    request = review.get(request_id)
    if request["provider"] != "http":
        return request
    with review.project.connect() as db:
        job = review_job(db, request_id)
    request["delivery_status"] = effective_status(request["status"], "http", job["state"] if job else None)
    request["job"] = dict(job) if job else None
    request["can_recover_response"] = request["status"] != "completed" and review_response_unknown(job)
    return request
