"""Short-lived, per-session decoded samples for interactive TXT layout preview."""
import threading
import time
from collections import OrderedDict

from yuecang.core.encoding import MAX_RECOVERY_BYTES, decode
from yuecang.formats.txt_layout import preview
from yuecang.storage.project import DomainError, uid


class TxtPreviews:
    def __init__(self):
        self.entries = OrderedDict()
        self.lock = threading.Lock()

    def section(self, session, layout, index, *, token=None, stream=None, encoding="auto"):
        with self.lock:
            now = time.monotonic()
            for key in list(self.entries):
                if self.entries[key][0] + 600 <= now:
                    del self.entries[key]
            if stream is not None:
                raw = stream.read(MAX_RECOVERY_BYTES + 1)
                if len(raw) > MAX_RECOVERY_BYTES:
                    raise DomainError("txt_preview_limit", "分段预览支持 16 MiB 以内的 TXT。较大文件可在导入选项选择分段方式后直接导入。", 413)
                try:
                    decoded, selected, ambiguous = decode(raw, encoding)
                except ValueError as exc:
                    raise DomainError("txt_preview", str(exc)) from exc
                token = uid()
                if len(self.entries) >= 2:
                    self.entries.popitem(last=False)
                self.entries[token] = (now, session, decoded, selected, ambiguous)
            if not isinstance(token, str) or token not in self.entries or self.entries[token][1] != session:
                raise DomainError("txt_preview_expired", "预览已过期，请重新读取文件。", 410)
            _, _, decoded, selected, ambiguous = self.entries[token]
            try:
                if type(index) is not int:
                    raise ValueError("预览位置必须是块编号")
                result = preview(decoded, layout, index)
            except ValueError as exc:
                raise DomainError("txt_preview", str(exc)) from exc
            self.entries.move_to_end(token)
            self.entries[token] = (now, session, decoded, selected, ambiguous)
            return {**result, "preview_id": token, "encoding": selected, "ambiguous": ambiguous}
