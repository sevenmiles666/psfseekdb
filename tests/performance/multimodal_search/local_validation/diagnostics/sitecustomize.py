"""Switch the disposable Adapter's TCP accept backlog on signal."""
import os
from pathlib import Path
import sys

if Path(sys.argv[0]).name == "database_adapter.py" and "MM_BACKLOG_CONTROL" in os.environ:
    import http.server
    import signal

    class AdjustableServer(http.server.ThreadingHTTPServer):
        def server_activate(self):
            super().server_activate()
            signal.signal(signal.SIGUSR1, lambda *_: self.socket.listen(128))
            signal.signal(signal.SIGUSR2, lambda *_: self.socket.listen(5))
            Path(os.environ["MM_BACKLOG_CONTROL"]).write_text(str(os.getpid()))

    http.server.ThreadingHTTPServer = AdjustableServer
