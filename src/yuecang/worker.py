"""Background coordinator and its owner in the HTTP process."""
import multiprocessing
from threading import Lock

from yuecang.jobs import worker_main
from yuecang.storage.project import DomainError


class WorkerCoordinator:
    def __init__(self, project_root, *, enabled):
        self._root = str(project_root)
        self._enabled = enabled
        self._closed = False
        self._process = None
        self._stop_writer = None
        self._lock = Lock()

    def status(self):
        with self._lock:
            if not self._enabled:
                return "disabled"
            if self._process is not None and self._process.exitcode is None:
                return "running"
            return "stopped"

    def start(self):
        with self._lock:
            if not self._enabled or self._closed:
                raise DomainError("worker_unavailable", "当前服务无法启动后台任务", 409)
            if self._process is not None:
                if self._process.exitcode is None:
                    return
                self._stop_writer.close()
                self._process.close()
                self._process = self._stop_writer = None

            context = multiprocessing.get_context("spawn")
            # Closing the writer signals EOF even if its owner exits abruptly.
            stop_reader, stop_writer = context.Pipe(duplex=False)
            process = context.Process(target=worker_main, args=(self._root, stop_reader))
            try:
                process.start()
            except BaseException:
                stop_writer.close()
                raise
            finally:
                stop_reader.close()
            self._process, self._stop_writer = process, stop_writer

    def close(self):
        with self._lock:
            self._closed = True
            process, stop_writer = self._process, self._stop_writer
            self._process = self._stop_writer = None
        if process is None:
            return
        stop_writer.close()
        process.join(4)
        if process.is_alive():
            process.terminate()
            process.join(3)
        if process.is_alive():
            process.kill()
            process.join(2)
        if not process.is_alive():
            process.close()


__all__ = ["WorkerCoordinator", "worker_main"]
