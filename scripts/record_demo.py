from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import sync_playwright
from sqlalchemy import text

from backend.database import Base, SessionLocal, engine
from backend.seed_data import seed_database

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = ROOT / "demo_frames"
VIDEO_OUT = ROOT / "demo_walkthrough.mp4"
CHROME_PATH = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def reset_and_seed_db() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        db.execute(text("DELETE FROM copilot_audit_logs"))
        db.execute(text("DELETE FROM copilot_messages"))
        db.execute(text("DELETE FROM copilot_tickets"))
        db.commit()
        seed_database(db)


def main() -> None:
    reset_and_seed_db()
    if ARTIFACTS_DIR.exists():
        shutil.rmtree(ARTIFACTS_DIR)
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    raw_video_dir = ARTIFACTS_DIR / "raw_video"
    raw_video_dir.mkdir(parents=True, exist_ok=True)

    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8765"],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )

    try:
        time.sleep(2.5)
        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path=CHROME_PATH,
                headless=True,
                args=["--no-sandbox"],
            )
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                record_video_dir=str(raw_video_dir),
                record_video_size={"width": 1440, "height": 900},
            )
            page = context.new_page()
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.wait_for_timeout(1400)
            page.screenshot(path=str(ARTIFACTS_DIR / "01_inbox_loaded.png"))

            # Scene 1: New Ticket (Dual Issue)
            page.click("#openNewTicketBtn")
            page.wait_for_timeout(700)
            page.click('[data-preset="multi"]')
            page.wait_for_timeout(800)
            page.screenshot(path=str(ARTIFACTS_DIR / "02_new_ticket_modal.png"))
            with page.expect_response(lambda r: "/api/tickets" in r.url and r.request.method == "POST", timeout=60000):
                page.click('#newTicketForm button[type="submit"]')
            page.wait_for_timeout(1200)
            page.screenshot(path=str(ARTIFACTS_DIR / "03_new_ticket_copilot_result.png"))
            page.click('[data-wb-tab="trace"]')
            page.wait_for_timeout(1200)
            page.screenshot(path=str(ARTIFACTS_DIR / "03b_context_tool_trace.png"))
            page.click('[data-wb-tab="draft"]')
            page.wait_for_timeout(500)

            # Scene 2: Multi-Turn Follow-Up on TKT-2001 (without re-asking for video)
            page.click('[data-ticket-id="TKT-2001"]')
            page.wait_for_timeout(1000)
            page.fill("#followUpMessage", "I already sent the video yesterday. Any update on my replacement?")
            page.wait_for_timeout(800)
            with page.expect_response(lambda r: "/api/tickets/TKT-2001/reply" in r.url, timeout=60000):
                page.click("#sendFollowUpBtn")
            page.wait_for_timeout(1800)
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(600)
            page.screenshot(path=str(ARTIFACTS_DIR / "04_followup_retained_video.png"))

            # Scene 3: Human Approval Gate -> Approve & Mark Sent
            with page.expect_response(lambda r: "/api/tickets/TKT-2001/approve" in r.url, timeout=60000):
                page.click("#approveSendBtn")
            page.wait_for_timeout(1800)
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(600)
            page.screenshot(path=str(ARTIFACTS_DIR / "05_approved_and_sent.png"))

            # Scene 4: Safety Escalation on TKT-2005
            page.click('[data-ticket-id="TKT-2005"]')
            page.wait_for_timeout(900)
            with page.expect_response(lambda r: "/api/tickets/TKT-2005/run-copilot" in r.url, timeout=60000):
                page.click("#runCopilotBtn")
            page.wait_for_timeout(1800)
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(600)
            page.screenshot(path=str(ARTIFACTS_DIR / "06_safety_escalation.png"))

            # Also show Policies & Audit Ledger modal briefly
            page.click("#openKnowledgeBtn")
            page.wait_for_timeout(900)
            page.click('[data-tab="audits"]')
            page.wait_for_timeout(1400)
            page.screenshot(path=str(ARTIFACTS_DIR / "07_audit_ledger.png"))

            video_path = page.video.path()
            context.close()
            browser.close()

        # Convert Playwright .webm to H.264 MP4 for universal playback
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(video_path),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(VIDEO_OUT),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        print(f"DEMO_VIDEO_CREATED: {VIDEO_OUT} ({VIDEO_OUT.stat().st_size} bytes)")
    finally:
        server.terminate()
        server.wait(timeout=5)
        reset_and_seed_db()


if __name__ == "__main__":
    main()
