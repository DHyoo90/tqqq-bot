import os
import json
import asyncio
import logging
from datetime import datetime, time
import pytz
import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# ───────────────────────────────────────────
# 설정 (환경변수로 관리)
# ───────────────────────────────────────────
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "YOUR_BOT_TOKEN")
CHAT_ID        = os.environ.get("CHAT_ID", "YOUR_CHAT_ID")
DATA_FILE      = "tqqq_data.json"
KST            = pytz.timezone("Asia/Seoul")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

# ───────────────────────────────────────────
# 데이터 저장/로드
# ───────────────────────────────────────────
DEFAULT_DATA = {
    "total_budget": 4680.0,       # 총 원금 (달러)
    "round_unit": 117.0,          # 1회 매수시도액 (total_budget / 40)
    "avg_price": 59.96,           # 현재 평단가
    "shares": 1,                  # 현재 보유 주수
    "current_round": 2,           # 현재 진행 회차
    "total_invested": 59.96,      # 총 투자금액
}

def load_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r") as f:
            return json.load(f)
    save_data(DEFAULT_DATA)
    return DEFAULT_DATA.copy()

def save_data(data):
    with open(DATA_FILE, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

# ───────────────────────────────────────────
# 텔레그램 메시지 전송
# ───────────────────────────────────────────
async def send_message(text: str):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}
    async with httpx.AsyncClient() as client:
        resp = await client.post(url, json=payload, timeout=10)
        if resp.status_code != 200:
            logging.error(f"텔레그램 전송 실패: {resp.text}")

# ───────────────────────────────────────────
# 계산 로직
# ───────────────────────────────────────────
def calc_orders(data: dict) -> dict:
    avg   = data["avg_price"]
    unit  = data["round_unit"]
    half  = unit / 2

    # 평단가 지정가 매수 (절반)
    limit_buy_price  = round(avg, 2)
    limit_buy_shares = max(1, int(half / avg))

    # LOC 큰수 매수 (절반, 평단 +12%)
    loc_price        = round(avg * 1.12, 2)
    loc_shares       = max(1, int(half / loc_price))

    # 지정가 매도 (평단 +10%, 전량)
    sell_price       = round(avg * 1.10, 2)
    shares           = data["shares"]

    return {
        "avg": avg,
        "limit_buy_price": limit_buy_price,
        "limit_buy_shares": limit_buy_shares,
        "loc_price": loc_price,
        "loc_shares": loc_shares,
        "sell_price": sell_price,
        "shares": shares,
        "current_round": data["current_round"],
        "total_invested": data["total_invested"],
        "total_budget": data["total_budget"],
    }

# ───────────────────────────────────────────
# 알림 메시지 포맷
# ───────────────────────────────────────────
def build_checklist(o: dict) -> str:
    now_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    remaining_rounds = 40 - o["current_round"] + 1
    progress = round((o["total_invested"] / o["total_budget"]) * 100, 1)

    msg = f"""
📊 <b>TQQQ 무한매수법 — {now_kst} KST</b>
━━━━━━━━━━━━━━━━━━━━
📌 <b>현황</b>
  • 현재 회차: {o['current_round']}회차
  • 현재 평단가: <b>${o['avg']:.2f}</b>
  • 보유 주수: {o['shares']}주
  • 총 투자금: ${o['total_invested']:.2f} / ${o['total_budget']:.2f} ({progress}%)
  • 남은 회차: {remaining_rounds}회차

━━━━━━━━━━━━━━━━━━━━
🛒 <b>오늘 매수 주문</b>

① 평단가 지정가 매수 (절반)
   → <b>${o['limit_buy_price']:.2f}</b> × {o['limit_buy_shares']}주

② LOC 큰수 매수 (절반, 평단+12%)
   → <b>${o['loc_price']:.2f}</b> × {o['loc_shares']}주

━━━━━━━━━━━━━━━━━━━━
💰 <b>오늘 매도 주문</b>

③ 전량 지정가 매도 (평단+10%)
   → <b>${o['sell_price']:.2f}</b> × {o['shares']}주 전량

━━━━━━━━━━━━━━━━━━━━
✅ <b>체크리스트</b>
□ 어젯밤 주문 체결 여부 확인
□ 평단가 업데이트 필요 시 /update 명령어 입력
□ ① 평단가 지정가 매수 주문 등록
□ ② LOC 큰수 매수 주문 등록
□ ③ 전량 지정가 매도 주문 등록
□ 주문 확인 후 취침 😴

━━━━━━━━━━━━━━━━━━━━
💡 장중 평단가보다 낮으면?
   → $117 전량 실시간 매수 후 /update 로 갱신!
"""
    return msg.strip()

# ───────────────────────────────────────────
# 업데이트 명령어 처리 (/update 평단가 주수 회차)
# 예: /update 57.50 3 3
# ───────────────────────────────────────────
async def handle_update_command(text: str):
    parts = text.strip().split()
    # /update 평단가 주수 회차
    if len(parts) < 4:
        await send_message(
            "⚠️ 사용법: <code>/update 평단가 보유주수 현재회차</code>\n"
            "예시: <code>/update 57.50 3 3</code>"
        )
        return

    try:
        new_avg    = float(parts[1])
        new_shares = int(parts[2])
        new_round  = int(parts[3])
    except ValueError:
        await send_message("⚠️ 숫자를 올바르게 입력해주세요.")
        return

    data = load_data()
    data["avg_price"]      = new_avg
    data["shares"]         = new_shares
    data["current_round"]  = new_round
    data["total_invested"] = round(new_avg * new_shares, 2)
    save_data(data)

    await send_message(
        f"✅ <b>업데이트 완료!</b>\n"
        f"  • 새 평단가: <b>${new_avg:.2f}</b>\n"
        f"  • 보유 주수: {new_shares}주\n"
        f"  • 현재 회차: {new_round}회차\n\n"
        f"내일 저녁 7시에 새 플랜으로 알림을 드릴게요 📬"
    )

# ───────────────────────────────────────────
# 텔레그램 폴링 (명령어 수신)
# ───────────────────────────────────────────
last_update_id = 0

async def poll_updates():
    global last_update_id
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates"
    params = {"timeout": 30, "offset": last_update_id + 1}
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.get(url, params=params, timeout=35)
            data = resp.json()
            for update in data.get("result", []):
                last_update_id = update["update_id"]
                msg = update.get("message", {})
                text = msg.get("text", "")
                if text.startswith("/update"):
                    await handle_update_command(text)
                elif text.startswith("/status"):
                    d = load_data()
                    o = calc_orders(d)
                    await send_message(build_checklist(o))
                elif text.startswith("/start"):
                    await send_message(
                        "👋 <b>TQQQ 무한매수법 봇 시작!</b>\n\n"
                        "매일 <b>오후 7시 KST</b>에 체크리스트를 보내드려요.\n\n"
                        "📌 <b>명령어</b>\n"
                        "/status — 지금 바로 체크리스트 보기\n"
                        "/update 평단가 주수 회차 — 데이터 업데이트\n"
                        "예: <code>/update 57.50 3 3</code>"
                    )
        except Exception as e:
            logging.warning(f"폴링 오류: {e}")

# ───────────────────────────────────────────
# 스케줄러 — 매일 오후 7시 KST 알림
# ───────────────────────────────────────────
async def scheduled_alert():
    data = load_data()
    o    = calc_orders(data)
    msg  = build_checklist(o)
    await send_message(msg)
    logging.info("✅ 스케줄 알림 전송 완료")

# ───────────────────────────────────────────
# 메인
# ───────────────────────────────────────────
async def main():
    logging.info("🤖 TQQQ 무한매수법 봇 시작")
    await send_message("🤖 <b>TQQQ 무한매수법 봇이 시작되었습니다!</b>\n매일 오후 7시 KST에 알림을 드릴게요.\n/status 로 지금 바로 확인 가능합니다.")

    scheduler = AsyncIOScheduler(timezone=KST)
    scheduler.add_job(scheduled_alert, "cron", hour=19, minute=0)
    scheduler.start()

    # 명령어 폴링 루프
    while True:
        await poll_updates()
        await asyncio.sleep(2)

if __name__ == "__main__":
    asyncio.run(main())
