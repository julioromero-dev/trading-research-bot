import http.server
import socketserver
import webbrowser
import threading
import os
import json
import glob
from concurrent.futures import ThreadPoolExecutor, as_completed

PORT = 8765
os.chdir(os.path.dirname(os.path.abspath(__file__)))


# ThreadingMixIn lets the server handle multiple requests at once.
# This matters because /api/live-prices fetches 17 prices and takes ~5-10 seconds —
# without threading, the whole server would freeze while that runs.
class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header('Cache-Control', 'no-store, must-revalidate')
        super().end_headers()

    def do_GET(self):
        if self.path == '/api/reports' or self.path.startswith('/api/reports?'):
            self._serve_reports_list()
        elif self.path == '/api/live-prices' or self.path.startswith('/api/live-prices?'):
            self._serve_live_prices()
        elif self.path == '/api/fill-stats' or self.path.startswith('/api/fill-stats?'):
            self._serve_fill_stats()
        elif self.path == '/api/scorecard' or self.path.startswith('/api/scorecard?'):
            self._serve_scorecard()
        else:
            super().do_GET()

    def _send_json(self, data):
        body = json.dumps(data).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_scorecard(self):
        """The money scorecard (fix plan G3): pipeline/scorecard.py, computed fresh from the CSVs."""
        try:
            from pipeline.scorecard import build_scorecard
            self._send_json(build_scorecard())
        except Exception as e:
            self.send_error(500, str(e))

    def _serve_reports_list(self):
        try:
            files = sorted(glob.glob('reports/txt/*.txt'), reverse=True)
            names = [os.path.basename(f) for f in files]
            body = json.dumps(names).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            self.send_error(500, str(e))

    def _serve_live_prices(self):
        try:
            from pipeline.scraper import get_price
            from pipeline.Assets import ASSETS

            result = {}

            def fetch_one(display_name, yahoo_symbol):
                try:
                    price = get_price(yahoo_symbol)
                    return display_name, float(price) if isinstance(price, (int, float)) else None
                except Exception:
                    return display_name, None

            # Fetch all 17 prices in parallel — reduces total wait from ~30s to ~5-8s
            with ThreadPoolExecutor(max_workers=6) as executor:
                futures = {
                    executor.submit(fetch_one, asset['display_name'], asset['yahoo_symbol']): key
                    for key, asset in ASSETS.items()
                }
                try:
                    for future in as_completed(futures, timeout=25):
                        try:
                            name, price = future.result()
                            result[name] = price
                        except Exception:
                            pass
                except Exception:
                    pass  # timeout — return whatever prices completed rather than failing

            body = json.dumps(result).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            self.send_error(500, str(e))

    def _serve_fill_stats(self):
        """
        How long, historically, a setup actually took to reach its entry price —
        computed fresh from the 5-year backtest log, grouped by asset class and
        mapped back to every individual asset. Answers "when will I actually hit
        the trade" with real numbers instead of a guess.
        """
        try:
            import csv
            from collections import defaultdict, Counter
            from pipeline.Assets import ASSETS
            from pipeline.fill_stats import fill_bucket

            mode_by_name = {a['display_name']: a['signal_mode'] for a in ASSETS.values()}
            counts = defaultdict(Counter)
            path = 'reports/tracker/backtest_log.csv'
            if os.path.exists(path):
                with open(path, 'r', newline='', encoding='utf-8') as f:
                    for row in csv.DictReader(f):
                        mode = mode_by_name.get(row.get('asset', ''))
                        if mode is None:
                            continue
                        bucket = fill_bucket(row)
                        if bucket is None:
                            continue
                        counts[mode][bucket] += 1

            result = {}
            for asset in ASSETS.values():
                mode = asset['signal_mode']
                c = counts.get(mode, Counter())
                total = sum(c.values())
                if total == 0:
                    continue
                result[asset['display_name']] = {
                    'same_day_pct':  round(100 * c['same_day']  / total),
                    'within_5d_pct': round(100 * c['within_5d'] / total),
                    'never_pct':     round(100 * c['never']     / total),
                    'n': total,
                }

            body = json.dumps(result).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            self.send_error(500, str(e))

    def log_message(self, format, *args):
        pass


def open_browser():
    webbrowser.open(f"http://localhost:{PORT}/dashboard.html")


print(f"Dashboard running at http://localhost:{PORT}/dashboard.html")
print("Press Ctrl+C to stop.\n")

threading.Timer(0.5, open_browser).start()

with ThreadingHTTPServer(("127.0.0.1", PORT), Handler) as httpd:
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
