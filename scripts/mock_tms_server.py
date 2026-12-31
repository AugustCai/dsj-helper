#!/usr/bin/env python3
"""测试用 TMS（模拟第三方任务管理系统开放接口，docs/34 对接契约的本地替身）。

仅用标准库；内存存储（重启即重置）。实现文档里的三个端点与主要校验/错误码：
- GET/POST /api/v1/integration/openapi/query  （别名 /api/v1/openapi/query）
- POST     /api/v1/integration/openapi/save   （新增 201 / 部分更新 200；status/progressPercent 禁止）
- POST     /api/v1/integration/openapi/progress（201；同日同内容 40902；已完结 40002）
鉴权：X-Api-Key / Authorization: Bearer / ?secret= / body.secret
调试：GET /__state（查看内存全部任务与调用日志，无需鉴权）、POST /__reset（重置为种子数据）

启动：python3 scripts/mock_tms_server.py --host 127.0.0.1 --port 13000 --secret test-tms-secret
"""
from __future__ import annotations

import argparse
import json
import re
import threading
import uuid
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

LOCK = threading.Lock()

CATEGORIES = [
    "数据接入", "数据下发", "数据勘误", "数据治理", "运维巡检", "其他工作", "平台功能", "数据服务", "数据授权", "专项工作",
]
URGENCIES = ["紧急优先", "每日盯办", "重要任务", "常规排期"]
USERS = ["系统管理员", "运维甲", "cai", "chenht", "tester"]
STATUS_LABELS = {
    "NOT_STARTED": "未启动",
    "DOING": "开展中",
    "BLOCKED": "受阻",
    "PENDING_CONFIRM": "待确认",
    "DONE": "已完成",
    "CANCELED": "已取消",
}
STATUS_TRANSITIONS = {"DOING", "BLOCKED", "PENDING_CONFIRM"}

STATE: dict = {"secret": "test-tms-secret", "next_id": 100, "tasks": [], "api_calls": [], "seq": 1}


def _today() -> str:
    return date.today().isoformat()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def seed() -> None:
    today = date.today()
    yday = (today - timedelta(days=1)).isoformat()
    STATE["next_id"] = 103
    STATE["tasks"] = [
        {
            "id": 101, "seqNo": 101,
            "title": "TMS测试任务A：数据接入异常排查",
            "requirement": "排查数据接入链路异常，并反馈结论。",
            "requirementType": "新增需求",
            "categoryName": "数据接入", "urgencyName": "每日盯办",
            "status": "DOING", "progressPercent": 40,
            "receivedDate": yday, "planStartDate": yday, "planEndDate": (today + timedelta(days=2)).isoformat(),
            "actualStartAt": f"{yday} 09:30:00", "actualEndAt": None,
            "reporterName": "系统管理员", "ownerName": "系统管理员", "assigneeNames": "运维甲",
            "createdAt": f"{yday} 09:00:00", "updatedAt": f"{today} 09:00:00",
            "rowVersion": 2,
            "progresses": [
                {"content": "开始排查数据接入链路", "percent": 20, "authorName": "运维甲", "createdAt": f"{yday} 10:00:00"},
                {"content": "定位到上游分区延迟，已通知业务方", "percent": 40, "authorName": "系统管理员", "createdAt": f"{today} 09:00:00"},
            ],
            "subtasks": [{"title": "检查上游分区", "sortNo": 1, "status": "DONE", "assigneeName": "运维甲", "completedAt": f"{yday} 11:00:00"}],
        },
        {
            "id": 102, "seqNo": 102,
            "title": "TMS测试任务B：常规数据服务需求",
            "requirement": "新增一个只读查询接口。",
            "requirementType": "新增需求",
            "categoryName": "其他工作", "urgencyName": "重要任务",
            "status": "NOT_STARTED", "progressPercent": 0,
            "receivedDate": today.isoformat(), "planStartDate": today.isoformat(), "planEndDate": (today + timedelta(days=5)).isoformat(),
            "actualStartAt": None, "actualEndAt": None,
            "reporterName": "cai", "ownerName": "cai", "assigneeNames": "系统管理员",
            "createdAt": f"{today} 08:30:00", "updatedAt": f"{today} 08:30:00",
            "rowVersion": 0,
            "progresses": [], "subtasks": [],
        },
    ]


def _find_task(task_id=None, seq_no=None):
    for t in STATE["tasks"]:
        if task_id is not None and int(t["id"]) == int(task_id):
            return t
        if seq_no is not None and int(t["seqNo"]) == int(seq_no):
            return t
    return None


def _public_task(t: dict) -> dict:
    d = {k: v for k, v in t.items() if k not in ("progresses", "subtasks")}
    d["statusLabel"] = STATUS_LABELS.get(t["status"], t["status"])
    d["progresses"] = list(t.get("progresses") or [])
    d["subtasks"] = list(t.get("subtasks") or [])
    return d


class Handler(BaseHTTPRequestHandler):
    server_version = "MockTMS/1.0"

    # ------------------------------------------------------------ utils
    def log_message(self, fmt, *args):  # 静音默认访问日志
        pass

    def _send(self, http_status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(http_status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _envelope(self, http_status: int, code: int, msg: str, data=None, trace: str | None = None) -> None:
        trace = trace or uuid.uuid4().hex
        STATE["api_calls"].append({"at": _now(), "traceId": trace, "http": http_status, "code": code, "msg": msg})
        self._send(http_status, {"code": code, "msg": msg, "data": data, "traceId": trace})

    def _read_params(self) -> tuple[dict, dict]:
        parsed = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        body = {}
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            raw = self.rfile.read(length)
            ctype = (self.headers.get("Content-Type") or "").lower()
            if "application/json" in ctype or raw[:1] in (b"{", b"["):
                try:
                    body = json.loads(raw.decode("utf-8")) or {}
                except ValueError:
                    body = {}
            else:
                try:
                    body = {k: v[-1] for k, v in parse_qs(raw.decode("utf-8")).items()}
                except Exception:  # noqa: BLE001
                    body = {}
        return q, body

    def _auth(self, q: dict, body: dict, path: str):
        header_key = self.headers.get("X-Api-Key")
        auth = self.headers.get("Authorization") or ""
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else None
        secret = header_key or bearer or q.get("secret") or (body.get("secret") if isinstance(body, dict) else None)
        if not secret:
            self._envelope(400, 40001, "缺少必填字段: secret（可用 body.secret / URL ?secret= / X-Api-Key 头 / Authorization: Bearer 秘钥）")
            return False
        if str(secret) != STATE["secret"]:
            self._envelope(403, 40301, "秘钥错误")
            return False
        return True

    # ------------------------------------------------------------ HTTP
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method: str):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        # 调试端点（无需鉴权）
        if path == "/__state" and method == "GET":
            self._send(200, {"secret": STATE["secret"], "tasks": STATE["tasks"], "api_calls": STATE["api_calls"][-50:], "users": USERS, "categories": CATEGORIES, "urgencies": URGENCIES})
            return
        if path == "/__reset" and method == "POST":
            with LOCK:
                STATE["secret"] = STATE.get("secret") or "test-tms-secret"
                STATE["api_calls"] = []
                seed()
            self._send(200, {"ok": True})
            return

        m = re.match(r"^/(?:api/v1/integration|api/v1)/openapi/(query|save|progress)$", path)
        if not m:
            if "/openapi" in path or path.startswith("/api/v1"):
                self._envelope(404, 40401, f"开放接口不存在：{method} {path}。可用：GET/POST /api/v1/integration/openapi/query、POST /api/v1/integration/openapi/save、POST /api/v1/integration/openapi/progress（亦可用 /api/v1/openapi/... 别名；无需登录态，凭秘钥调用）")
            else:
                self._send(404, {"error": "not found"})
            return
        endpoint = m.group(1)
        if method == "GET" and endpoint != "query":
            self._envelope(404, 40401, f"开放接口不存在：{method} {path}（save/progress 仅支持 POST）")
            return
        q, body = self._read_params()
        if not self._auth(q, body, path):
            return
        with LOCK:
            if endpoint == "query":
                self._handle_query(q, body)
            elif endpoint == "save":
                if method != "POST":
                    self._envelope(404, 40401, "save 仅支持 POST")
                    return
                self._handle_save(body)
            else:
                if method != "POST":
                    self._envelope(404, 40401, "progress 仅支持 POST")
                    return
                self._handle_progress(body)

    # ------------------------------------------------------------ query
    def _handle_query(self, q: dict, body: dict):
        params = {**q}
        for k, v in (body or {}).items():
            if k != "secret":
                params[k] = v
        allowed = {"secret", "taskId", "taskStartFrom", "taskStartTo", "reporter", "owner", "assignee", "keyword"}
        unknown = [k for k in params if k not in allowed]
        if unknown:
            self._envelope(400, 40001, f"openapi/query 不支持字段: {', '.join(unknown)}（支持字段：secret、taskId、taskStartFrom、taskStartTo、reporter、owner、assignee、keyword）")
            return
        task_id = params.get("taskId")
        s_from, s_to = params.get("taskStartFrom"), params.get("taskStartTo")
        if task_id not in (None, ""):
            try:
                task_id = int(task_id)
            except (TypeError, ValueError):
                self._envelope(400, 40001, "taskId 必须为整数")
                return
        elif not (s_from and s_to):
            self._envelope(400, 40001, "taskId 与时间范围（taskStartFrom + taskStartTo）二者必须有其一")
            return
        else:
            for label, v in (("taskStartFrom", s_from), ("taskStartTo", s_to)):
                try:
                    date.fromisoformat(str(v)[:10])
                except ValueError:
                    self._envelope(400, 40001, f"{label} 日期格式应为 YYYY-MM-DD")
                    return

        items = []
        for t in STATE["tasks"]:
            if task_id is not None and int(t["id"]) != task_id:
                continue
            if task_id is None:
                if not (str(s_from)[:10] <= str(t.get("receivedDate") or "") <= str(s_to)[:10]):
                    continue
            if params.get("owner") and str(t.get("ownerName") or "") != str(params["owner"]):
                continue
            if params.get("reporter") and str(t.get("reporterName") or "") != str(params["reporter"]):
                continue
            if params.get("assignee"):
                names = re.split(r"[、,，;；]+", str(t.get("assigneeNames") or ""))
                if str(params["assignee"]) not in [n.strip() for n in names]:
                    continue
            if params.get("keyword"):
                kw = str(params["keyword"])
                if kw not in (t.get("title") or "") and kw not in (t.get("requirement") or ""):
                    continue
            items.append(_public_task(t))
        self._envelope(200, 0, "OK", {"total": len(items), "items": items})

    # ------------------------------------------------------------ save
    def _handle_save(self, body: dict):
        if "status" in body or "progressPercent" in body:
            self._envelope(400, 40002, "任务状态与进度百分比不允许通过本接口修改，请在系统内按流程流转")
            return
        title = str(body.get("title") or "").strip()
        task_id = body.get("taskId")
        seq_no = body.get("seqNo")
        action = body.get("action")
        updating = task_id not in (None, "") or seq_no not in (None, "")
        if action == "update" and not updating:
            self._envelope(400, 40001, "更新任务必须携带任务主键：taskId（任务ID）或 seqNo（任务编号）二者之一")
            return

        # 名称校验辅助
        def check_names(fields: dict):
            if "categoryName" in fields and fields["categoryName"] not in CATEGORIES:
                return f"大类不存在：{fields['categoryName']}"
            if "urgencyName" in fields and fields["urgencyName"] not in URGENCIES:
                return f"紧急程度不存在：{fields['urgencyName']}"
            if "ownerName" in fields and fields["ownerName"] not in USERS:
                return f"责任人不存在：{fields['ownerName']}"
            if "reporterName" in fields and fields["reporterName"] and fields["reporterName"] not in USERS:
                return f"需求提出人不存在：{fields['reporterName']}"
            if "assigneeNames" in fields:
                for n in re.split(r"[、,，;；]+", str(fields.get("assigneeNames") or "")):
                    n = n.strip()
                    if n and n not in USERS:
                        return f"实施人不存在：{n}"
            return None

        if updating:
            t = _find_task(task_id, seq_no)
            if t is None:
                self._envelope(404, 40401, "待更新的任务不存在")
                return
            if "title" in body:
                title = str(body.get("title") or "").strip()
                if not (2 <= len(title) <= 120):
                    self._envelope(400, 40001, "标题长度需为 2~120 字")
                    return
            err = check_names({k: body.get(k) for k in ("categoryName", "urgencyName", "ownerName", "reporterName", "assigneeNames") if k in body})
            if err:
                self._envelope(400, 40001, err)
                return
            if "planStartDate" in body and "planEndDate" in body and body.get("planEndDate") and body.get("planStartDate"):
                if str(body["planEndDate"])[:10] < str(body["planStartDate"])[:10]:
                    self._envelope(400, 40001, "计划完成日期不得早于计划开始日期")
                    return
            for k in ("title", "categoryName", "urgencyName", "ownerName", "reporterName", "assigneeNames", "receivedDate", "planStartDate", "planEndDate", "requirement", "requirementType"):
                if k in body and body[k] is not None:
                    t[k] = body[k]
            t["updatedAt"] = _now()
            t["rowVersion"] = int(t.get("rowVersion") or 0) + 1
            data = {"id": t["id"], "seqNo": t["seqNo"], "action": "update", "task": self._task_brief(t)}
            self._envelope(200, 0, "OK", data)
            return

        # create
        for req in ("title", "categoryName", "urgencyName", "ownerName", "receivedDate"):
            if not str(body.get(req) or "").strip():
                self._envelope(400, 40001, f"缺少必填字段: {req}")
                return
        title = str(body.get("title")).strip()
        if not (2 <= len(title) <= 120):
            self._envelope(400, 40001, "标题长度需为 2~120 字")
            return
        err = check_names({k: body.get(k) for k in ("categoryName", "urgencyName", "ownerName", "reporterName", "assigneeNames") if k in body})
        if err:
            self._envelope(400, 40001, err)
            return
        try:
            date.fromisoformat(str(body.get("receivedDate"))[:10])
        except ValueError:
            self._envelope(400, 40001, "receivedDate 日期格式应为 YYYY-MM-DD")
            return
        if body.get("requirement") and len(str(body["requirement"])) > 5000:
            self._envelope(400, 40001, "requirement 不能超过 5000 字")
            return
        rtype = str(body.get("requirementType") or "新增需求")
        if rtype not in ("新增需求", "问题报障"):
            rtype = "新增需求"
        STATE["next_id"] += 1
        tid = STATE["next_id"]
        now = _now()
        t = {
            "id": tid, "seqNo": tid, "title": title, "requirement": str(body.get("requirement") or ""),
            "requirementType": rtype, "categoryName": body["categoryName"], "urgencyName": body["urgencyName"],
            "status": "NOT_STARTED", "progressPercent": 0,
            "receivedDate": str(body["receivedDate"])[:10],
            "planStartDate": str(body.get("planStartDate") or "")[:10] or None,
            "planEndDate": str(body.get("planEndDate") or "")[:10] or None,
            "actualStartAt": None, "actualEndAt": None,
            "reporterName": body.get("reporterName"), "ownerName": body["ownerName"], "assigneeNames": body.get("assigneeNames"),
            "createdAt": now, "updatedAt": now, "rowVersion": 0, "progresses": [], "subtasks": [],
        }
        STATE["tasks"].append(t)
        self._envelope(201, 0, "OK", {"id": tid, "seqNo": tid, "action": "create", "task": self._task_brief(t)})

    def _task_brief(self, t: dict) -> dict:
        return {
            "taskId": t["id"], "seqNo": t["seqNo"], "title": t["title"], "requirement": t.get("requirement"),
            "requirementType": t.get("requirementType"), "categoryName": t.get("categoryName"), "urgencyName": t.get("urgencyName"),
            "status": t["status"], "statusLabel": STATUS_LABELS.get(t["status"], t["status"]),
            "receivedDate": t.get("receivedDate"), "planStartDate": t.get("planStartDate"), "planEndDate": t.get("planEndDate"),
            "progressPercent": t.get("progressPercent", 0), "reporterName": t.get("reporterName"),
            "ownerName": t.get("ownerName"), "assigneeNames": t.get("assigneeNames"), "rowVersion": t.get("rowVersion", 0),
        }

    # ------------------------------------------------------------ progress
    def _handle_progress(self, body: dict):
        task_id, seq_no = body.get("taskId"), body.get("seqNo")
        if task_id in (None, "") and seq_no in (None, ""):
            self._envelope(400, 40001, "缺少任务主键：taskId 或 seqNo 必须二选一")
            return
        try:
            t = _find_task(task_id if task_id not in (None, "") else None, seq_no if seq_no not in (None, "") else None)
        except (TypeError, ValueError):
            self._envelope(400, 40001, "taskId/seqNo 必须为整数")
            return
        if t is None:
            self._envelope(404, 40401, "任务不存在")
            return
        content = str(body.get("content") or "").strip()
        if not content:
            self._envelope(400, 40001, "缺少必填字段: content")
            return
        if len(content) > 2000:
            self._envelope(400, 40001, "content 不能超过 2000 字")
            return
        if t["status"] in ("DONE", "CANCELED"):
            self._envelope(400, 40002, "已「完成/取消」状态的任务不再接受进展汇报")
            return
        status_after = body.get("statusAfter")
        if status_after is not None and str(status_after) not in STATUS_TRANSITIONS:
            if str(status_after) in ("DONE", "CANCELED"):
                self._envelope(400, 40002, "完成/取消须在系统内按流程确认，开放接口仅支持 DOING/BLOCKED/PENDING_CONFIRM")
            else:
                self._envelope(400, 40001, f"statusAfter 非法：{status_after}（仅允许 DOING/BLOCKED/PENDING_CONFIRM）")
            return
        if status_after == "BLOCKED":
            br = str(body.get("blockReason") or "").strip()
            if len(br) < 5:
                self._envelope(400, 40002, "阻塞（BLOCKED）时必须填写 blockReason，且不少于 5 个字")
                return
        pct = body.get("percentAfter")
        if pct is not None:
            try:
                pct_int = int(pct)
                if isinstance(pct, bool) or float(pct) != pct_int:
                    raise ValueError
            except (TypeError, ValueError):
                self._envelope(400, 40001, "percentAfter 必须为 0~98 的整数")
                return
            if not 0 <= pct_int <= 98:
                self._envelope(400, 40001, "percentAfter 必须为 0~98 的整数（100% 由系统内确认完成写入）")
                return
        progress_date = str(body.get("progressDate") or _today())[:10]
        try:
            pd = date.fromisoformat(progress_date)
        except ValueError:
            self._envelope(400, 40001, "progressDate 日期格式应为 YYYY-MM-DD")
            return
        if pd > date.today():
            self._envelope(400, 40002, "progressDate 不能晚于今天")
            return
        reporter = body.get("reporterName")
        if reporter not in (None, ""):
            if reporter not in USERS:
                self._envelope(400, 40001, f"汇报人不存在：{reporter}")
                return
            reporter_name = str(reporter)
        else:
            reporter_name = "第三方对接"
        # 幂等：同任务同日同内容 → 40902
        for p in t.get("progresses") or []:
            if p.get("progressDate") == progress_date and p.get("content") == content:
                self._envelope(409, 40902, "重复汇报：同任务同日同内容已存在")
                return
        created_ts = _now() if pd == date.today() else f"{progress_date} {_now()[11:]}"
        t.setdefault("progresses", []).append({"content": content, "percent": pct if pct is not None else t.get("progressPercent", 0), "authorName": reporter_name, "createdAt": created_ts, "progressDate": progress_date})
        if len(t["progresses"]) > 20:
            t["progresses"] = t["progresses"][-20:]
        if pct is not None:
            t["progressPercent"] = int(pct)
        if status_after:
            if t["status"] == "NOT_STARTED" and status_after == "DOING":
                t["actualStartAt"] = t.get("actualStartAt") or created_ts
            t["status"] = str(status_after)
        t["updatedAt"] = created_ts
        t["rowVersion"] = int(t.get("rowVersion") or 0) + 1
        self._envelope(201, 0, "OK", {
            "action": "progress",
            "task": {"taskId": t["id"], "seqNo": t["seqNo"], "progressPercent": t.get("progressPercent", 0), "status": t["status"], "statusLabel": STATUS_LABELS.get(t["status"], t["status"])},
            "progress": {"progressDate": progress_date},
        })


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=13000)
    ap.add_argument("--secret", default="test-tms-secret")
    args = ap.parse_args()
    seed()
    STATE["secret"] = args.secret
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Mock TMS listening on http://{args.host}:{args.port}/api/v1/integration (secret={args.secret})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
