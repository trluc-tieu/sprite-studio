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

    def interrupt(self) -> None:
        self.http.post(f"{self.url}/interrupt")

    def delete_from_queue(self, prompt_id: str) -> None:
        self.http.post(f"{self.url}/queue", json={"delete": [prompt_id]})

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
