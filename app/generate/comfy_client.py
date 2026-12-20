"""Gọi API của ComfyUI: tải ảnh lên, xếp lượt chạy, đọc kết quả."""
from __future__ import annotations

import uuid

import httpx


class ComfyError(RuntimeError):
    pass


class ComfyClient:
    def __init__(self, url: str, timeout: float = 30):
        self.url = url.rstrip("/")
        self.client_id = uuid.uuid4().hex
        self.http = httpx.Client(timeout=timeout)

    def upload_image(self, data: bytes, name: str, subfolder: str = "sprite_studio") -> str:
        """Trả về tên dùng cho node LoadImage (subfolder/name)."""
        r = self.http.post(f"{self.url}/upload/image",
                           files={"image": (name, data, "image/png")},
                           data={"subfolder": subfolder, "type": "input", "overwrite": "true"})
        r.raise_for_status()
        j = r.json()
        return f"{j['subfolder']}/{j['name']}" if j.get("subfolder") else j["name"]

    def queue(self, prompt: dict) -> str:
        r = self.http.post(f"{self.url}/prompt", json={"prompt": prompt, "client_id": self.client_id})
        if r.status_code != 200:
            try:
                detail = r.json()
            except Exception:
                detail = r.text
            raise ComfyError(f"ComfyUI từ chối workflow: {_short_error(detail)}")
        return r.json()["prompt_id"]

    def history(self, prompt_id: str) -> dict | None:
        r = self.http.get(f"{self.url}/history/{prompt_id}")
        r.raise_for_status()
        return r.json().get(prompt_id)

    def queue_position(self, prompt_id: str) -> int | None:
        """0 = đang chạy, n = còn n lượt phía trước, None = không còn trong hàng đợi."""
        r = self.http.get(f"{self.url}/queue")
        r.raise_for_status()
        q = r.json()
        if any(item[1] == prompt_id for item in q.get("queue_running", [])):
            return 0
        pending = sorted(q.get("queue_pending", []), key=lambda it: it[0])
        for i, item in enumerate(pending):
            if item[1] == prompt_id:
                return i + 1
        return None

    def queue_items(self) -> list[tuple[str, bool, dict]]:
        """Các lượt trong hàng đợi ComfyUI: (prompt_id, đang chạy?, workflow)."""
        r = self.http.get(f"{self.url}/queue")
        r.raise_for_status()
        q = r.json()
        out = []
        for key, running in (("queue_running", True), ("queue_pending", False)):
            for item in q.get(key, []):
                if len(item) > 2:
                    out.append((item[1], running, item[2] if isinstance(item[2], dict) else {}))
        return out

    def interrupt(self, prompt_id: str | None = None) -> None:
        """Dừng lượt đang chạy. Có prompt_id thì ComfyUI bản mới chỉ dừng đúng lượt đó."""
        self.http.post(f"{self.url}/interrupt", json={"prompt_id": prompt_id} if prompt_id else {})

    def delete_from_queue(self, prompt_id: str) -> None:
        self.http.post(f"{self.url}/queue", json={"delete": [prompt_id]})

    def model_options(self, classes: list[str]) -> dict[str, list[str]]:
        """Danh sách file mô hình ComfyUI thấy cho từng node nạp mô hình (ô chọn đầu tiên của node).
        Node không hỏi được thì bỏ qua (để mặc định)."""
        out: dict[str, list[str]] = {}
        for cls in dict.fromkeys(classes):
            try:
                r = self.http.get(f"{self.url}/object_info/{cls}")
                r.raise_for_status()
                req = r.json()[cls]["input"]["required"]
            except Exception:
                continue
            for spec in req.values():
                if not isinstance(spec, (list, tuple)) or not spec:
                    continue
                if isinstance(spec[0], list):                      # kiểu cũ: [[lựa chọn...], {...}]
                    out[cls] = [str(x) for x in spec[0]]
                    break
                if spec[0] == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):   # kiểu mới
                    out[cls] = [str(x) for x in spec[1].get("options", [])]
                    break
        return out

    def view(self, filename: str, subfolder: str = "", kind: str = "output") -> bytes:
        r = self.http.get(f"{self.url}/view", params={"filename": filename, "subfolder": subfolder, "type": kind},
                          timeout=120)
        r.raise_for_status()
        return r.content


def _short_error(detail) -> str:
    if isinstance(detail, dict):
        err = detail.get("error", {})
        msg = err.get("message", "") if isinstance(err, dict) else str(err)
        nodes = detail.get("node_errors", {}) or {}
        parts = [msg]
        for nid, ne in list(nodes.items())[:3]:
            for e in ne.get("errors", [])[:2]:
                parts.append(f"node {nid} ({ne.get('class_type')}): {e.get('message')} {e.get('details', '')}".strip())
        return "; ".join(p for p in parts if p)
    return str(detail)[:500]
