import subprocess
import sys
import time
import platform
import csv
import threading
import statistics
from datetime import datetime, timezone
from typing import List, Tuple, Optional
import tkinter as tk
from tkinter import ttk, scrolledtext
import os

# --- CONFIG ---
PING_TARGETS = [
    "1.1.1.1",      # Cloudflare
    "8.8.8.8",      # Google
    "9.9.9.9",      # Quad9
]
PING_INTERVAL_SEC = 1
SPEEDTEST_INTERVAL_SEC = 600
TOTAL_RUN_SECONDS = 3 * 60 * 60
CSV_FILE = "net_monitor_log.csv"

# --- GLOBALS ---
ping_results = {host: [] for host in PING_TARGETS}
stop_event = threading.Event()
gui_log_queue = []


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ping_once(host: str) -> Tuple[bool, Optional[float]]:
    system = platform.system().lower()
    if system == "windows":
        cmd = ["ping", "-n", "1", "-w", "1000", host]
        creationflags = subprocess.CREATE_NO_WINDOW
    else:
        cmd = ["ping", "-c", "1", "-W", "1", host]
        creationflags = 0

    try:
        proc = subprocess.run(
            cmd, 
            capture_output=True, 
            text=True, 
            timeout=5,
            creationflags=creationflags if system == "windows" else 0
        )
        output = proc.stdout

        if proc.returncode != 0:
            return False, None

        if system == "windows":
            for line in output.splitlines():
                line = line.strip()
                if "Average =" in line:
                    parts = line.split(",")
                    for p in parts:
                        p = p.strip()
                        if p.startswith("Average ="):
                            rtt_str = p.split("=")[1].strip().replace("ms", "")
                            return True, float(rtt_str)
                if "time=" in line:
                    idx = line.find("time=")
                    if idx != -1:
                        sub = line[idx + 5:]
                        rtt_str = ""
                        for ch in sub:
                            if ch.isdigit() or ch == ".":
                                rtt_str += ch
                            else:
                                break
                        if rtt_str:
                            return True, float(rtt_str)
        else:
            for line in output.splitlines():
                line = line.strip()
                if "time=" in line:
                    idx = line.find("time=")
                    sub = line[idx + 5:]
                    rtt_str = ""
                    for ch in sub:
                        if ch.isdigit() or ch == ".":
                            rtt_str += ch
                        else:
                            break
                    if rtt_str:
                        return True, float(rtt_str)

        return False, None

    except Exception:
        return False, None


def ping_loop(host: str):
    while not stop_event.is_set():
        ts = now_utc_iso()
        success, rtt = ping_once(host)
        ping_results[host].append((ts, success, rtt))
        time.sleep(PING_INTERVAL_SEC)


def run_speedtest():
    try:
        import speedtest
        from speedtest import ConfigRetrievalError
    except ImportError:
        gui_log_queue.append("ERROR: speedtest-cli not installed. Run: pip install speedtest-cli")
        return None

    try:
        s = speedtest.Speedtest(secure=True)
        s.get_best_server()
        download = s.download()
        upload = s.upload()
        ping_ms = s.results.ping
        return {
            "download_bps": download,
            "upload_bps": upload,
            "ping_ms": ping_ms,
        }
    except Exception as e:
        gui_log_queue.append(f"Speedtest error: {str(e)}")
        return None


def compute_latency_stats(records: List[Tuple[str, bool, Optional[float]]]):
    if not records:
        return {
            "total_pings": 0,
            "success_pings": 0,
            "loss_pct": 0.0,
            "min_rtt_ms": None,
            "max_rtt_ms": None,
            "avg_rtt_ms": None,
            "jitter_ms": None,
        }

    successes = [r[1] for r in records]
    rtts = [r[2] for r in records if r[1] and r[2] is not None]

    total = len(records)
    ok = sum(successes)
    lost = total - ok
    loss_pct = (lost / total * 100.0) if total > 0 else 0.0

    if rtts:
        min_rtt = min(rtts)
        max_rtt = max(rtts)
        avg_rtt = sum(rtts) / len(rtts)
        jitter = statistics.pstdev(rtts)
    else:
        min_rtt = max_rtt = avg_rtt = jitter = None

    return {
        "total_pings": total,
        "success_pings": ok,
        "loss_pct": loss_pct,
        "min_rtt_ms": min_rtt,
        "max_rtt_ms": max_rtt,
        "avg_rtt_ms": avg_rtt,
        "jitter_ms": jitter,
    }


class NetworkMonitorGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Network Monitor")
        self.root.geometry("750x600")
        self.root.minsize(700, 550)
        self.monitoring = False
        self.monitor_thread = None
        self.csv_writer = None
        self.csv_file = None
        
        # Status frame
        status_frame = ttk.LabelFrame(root, text="Status", padding=10)
        status_frame.pack(fill="x", padx=10, pady=5)
        
        self.status_label = ttk.Label(status_frame, text="Ready to start", font=("Arial", 10, "bold"))
        self.status_label.pack()
        
        self.time_label = ttk.Label(status_frame, text="", font=("Arial", 9))
        self.time_label.pack()
        
        # Stats frame
        stats_frame = ttk.LabelFrame(root, text="Live Statistics", padding=10)
        stats_frame.pack(fill="both", expand=True, padx=10, pady=5)
        
        self.stats_text = scrolledtext.ScrolledText(stats_frame, height=12, width=80, font=("Courier", 9))
        self.stats_text.pack(fill="both", expand=True)
        
        # Log frame
        log_frame = ttk.LabelFrame(root, text="Activity Log", padding=10)
        log_frame.pack(fill="both", expand=True, padx=10, pady=5)
        
        self.log_text = scrolledtext.ScrolledText(log_frame, height=6, width=80, font=("Courier", 8))
        self.log_text.pack(fill="both", expand=True)
        
        # Control frame
        control_frame = ttk.Frame(root, padding=10)
        control_frame.pack(fill="x", padx=10, pady=10, side="bottom")
        
        self.start_btn = ttk.Button(control_frame, text="▶ Start Monitoring (3 hours)", command=self.start_monitoring, width=25)
        self.start_btn.pack(side="left", padx=5)
        
        self.stop_btn = ttk.Button(control_frame, text="⬛ Stop", command=self.stop_monitoring, state="disabled", width=12)
        self.stop_btn.pack(side="left", padx=5)
        
        ttk.Button(control_frame, text="🗑 Clear Log", command=self.clear_log, width=12).pack(side="left", padx=5)
        ttk.Button(control_frame, text="📄 Open CSV", command=self.open_csv, width=12).pack(side="left", padx=5)
        
        self.update_gui()
    
    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.insert("end", f"[{timestamp}] {message}\n")
        self.log_text.see("end")
    
    def clear_log(self):
        self.log_text.delete("1.0", "end")
    
    def open_csv(self):
        if os.path.exists(CSV_FILE):
            if platform.system() == "Windows":
                os.startfile(CSV_FILE)
            elif platform.system() == "Darwin":
                subprocess.run(["open", CSV_FILE])
            else:
                subprocess.run(["xdg-open", CSV_FILE])
        else:
            self.log("CSV file not found yet")
    
    def start_monitoring(self):
        self.monitoring = True
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        stop_event.clear()
        
        # Clear previous results
        for host in PING_TARGETS:
            ping_results[host].clear()
        
        self.log(f"Starting monitoring for {TOTAL_RUN_SECONDS/3600:.1f} hours")
        self.log(f"Targets: {', '.join(PING_TARGETS)}")
        
        self.monitor_thread = threading.Thread(target=self.monitor_worker, daemon=True)
        self.monitor_thread.start()
    
    def stop_monitoring(self):
        self.log("Stopping monitoring...")
        self.monitoring = False
        stop_event.set()
        self.start_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
    
    def monitor_worker(self):
        start_time = time.time()
        
        # Start ping threads
        threads = []
        for host in PING_TARGETS:
            t = threading.Thread(target=ping_loop, args=(host,), daemon=True)
            t.start()
            threads.append(t)
        
        # Prepare CSV
        self.csv_file = open(CSV_FILE, "w", newline="")
        self.csv_writer = csv.writer(self.csv_file)
        self.csv_writer.writerow([
            "timestamp", "event_type", "host", "ping_success", "ping_rtt_ms",
            "speedtest_download_bps", "speedtest_upload_bps", "speedtest_ping_ms"
        ])
        
        next_speedtest = start_time
        written_idx = {host: 0 for host in PING_TARGETS}
        
        while self.monitoring and (time.time() - start_time < TOTAL_RUN_SECONDS):
            now = time.time()
            
            # Flush ping results
            for host in PING_TARGETS:
                records = ping_results[host]
                idx = written_idx[host]
                while idx < len(records):
                    ts, success, rtt = records[idx]
                    self.csv_writer.writerow([
                        ts, "ping", host, int(success), 
                        rtt if rtt is not None else "", "", "", ""
                    ])
                    idx += 1
                written_idx[host] = idx
            
            # Speedtest
            if now >= next_speedtest:
                ts = now_utc_iso()
                self.log("Running speedtest...")
                st = run_speedtest()
                if st is not None:
                    self.csv_writer.writerow([
                        ts, "speedtest", "speedtest", "", "",
                        st["download_bps"], st["upload_bps"], st["ping_ms"]
                    ])
                    self.log(f"Speedtest: ↓{st['download_bps']/1e6:.1f} Mbps, ↑{st['upload_bps']/1e6:.1f} Mbps, {st['ping_ms']:.1f}ms")
                next_speedtest = now + SPEEDTEST_INTERVAL_SEC
            
            time.sleep(0.5)
        
        # Cleanup
        stop_event.set()
        for t in threads:
            t.join(timeout=2)
        
        if self.csv_file:
            self.csv_file.close()
        
        self.log(f"Monitoring completed. Log saved to: {CSV_FILE}")
        self.monitoring = False
        self.root.after(0, lambda: self.start_btn.config(state="normal"))
        self.root.after(0, lambda: self.stop_btn.config(state="disabled"))
    
    def update_gui(self):
        # Update time remaining
        if self.monitoring and self.monitor_thread and self.monitor_thread.is_alive():
            self.status_label.config(text="🟢 Monitoring Active", foreground="green")
        else:
            self.status_label.config(text="⚫ Stopped", foreground="gray")
        
        # Update stats
        stats_lines = []
        for host in PING_TARGETS:
            if ping_results[host]:
                stats = compute_latency_stats(ping_results[host])
                stats_lines.append(f"📡 {host}")
                stats_lines.append(f"   Pings: {stats['total_pings']} | Success: {stats['success_pings']} | Loss: {stats['loss_pct']:.1f}%")
                if stats['avg_rtt_ms']:
                    stats_lines.append(f"   RTT: avg={stats['avg_rtt_ms']:.1f}ms min={stats['min_rtt_ms']:.1f}ms max={stats['max_rtt_ms']:.1f}ms")
                    stats_lines.append(f"   Jitter: {stats['jitter_ms']:.2f}ms")
                stats_lines.append("")
        
        if stats_lines:
            self.stats_text.delete("1.0", "end")
            self.stats_text.insert("1.0", "\n".join(stats_lines))
        
        # Process log queue
        while gui_log_queue:
            self.log(gui_log_queue.pop(0))
        
        self.root.after(1000, self.update_gui)


def main():
    root = tk.Tk()
    app = NetworkMonitorGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
