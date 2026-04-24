import os
import json
import asyncio
import logging
from datetime import datetime
import pytz
import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# ───────────────────────────────────────────
# 설정 (환경변수로 관리)
# ───────────────────────────────────────────
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "YOUR_BOT_TOKEN")
CHAT_ID        = os.environ.get("CHAT_ID", "YOUR_CHAT_ID")

# 한국투자증권 API
KIS_APP_KEY    = os.environ.get("KIS_APP_KEY", "")
KIS_APP_SECRET = os.environ.get("KIS_APP_SECRET", "")
KIS_ACCOUNT_NO = os.environ.get("KIS_ACCOUNT_NO", "")   # 계좌번호 앞 8자리
KIS_ACCOUNT_PD = os.environ.get("KIS_ACCOUNT_PD", "01") # 계좌 상품코드 (보통 01)
KIS_BASE_URL   = "https://openapi.koreainvestment.com:9443"

DATA_FILE = "tqqq_data.json"
TOKEN_FILE = "kis_token.json"
KST = pytz.timezone("Asia/Seoul")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

# ───────────────────────────────────────────
# 데이터 저장/로드
# ───────────────────────────────────────────
DEFAULT_DATA = {
    "total_budget": 4680.0,
    "round_unit": 117.0,
    "avg_price": 59.96,
    "shares": 1,
    "current_round": 2,
    "total_invested": 59.96,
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
# 한국투자증권 Access Token 관리
# ───────────────────────────────────────────
async def get_kis_token() -> str:
    """캐시된 토큰 반환, 없으면 새로 발급"""
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "r") as f:
            cache = json.load(f)
        expires_at = datetime.fromisoformat(cache["expires_at"])
        if datetime.now() < expires_at:
            return cache["access_token"]

    url = f"{KIS_BASE_URL}/oauth2/tokenP"
    payload = {
        "grant_type": "client_credentials",
        "appkey": KIS_APP_KEY,
        "appsecret": KIS_APP_SECRET,
    }
    async with httpx.AsyncClient() as client:
        resp = await client.post(url, json=payload, timeout=10)
        data = resp.json()

    token = data["access_token"]
    from datetime import timedelta
    expires_at = datetime.now() + timedelta(hours=23)
    with open(TOKEN_FILE, "w") as f:
        json.dump({"access_token": token, "expires_at": expires_at.isoformat()}, f)
    return token

# ───────────────────────────────────────────
# 한국투자증권 — 해외주식 잔고 조회
# ───────────────────────────────────────────
async def get_kis_balance() -> dict:
    """
    반환: {
        "stock_usd": 주식 평가금(달러),
        "cash_usd": 보유 달러,
        "cash_krw": 보유 원화,
        "tqqq_shares": TQQQ 보유 주수,
        "tqqq_avg": TQQQ 평균단가,
        "tqqq_current": TQQQ 현재가,
        "tqqq_profit_pct": 수익률
    }
    """
    token = await get_kis_token()
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": KIS_APP_KEY,
        "appsecret": KIS_APP_SECRET,
        "tr_id": "TTTS3012R",  # 해외주식 잔고
        "content-type": "application/json; charset=utf-8",
    }
    params = {
        "CANO": KIS_ACCOUNT_NO,
        "ACNT_PRDT_CD": KIS_ACCOUNT_PD,
        "OVRS_EXCG_CD": "NASD",
        "TR_CRCY_CD": "USD",
        "CTX_AREA_FK200": "",
        "CTX_AREA_NK200": "",
    }
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            f"{KIS_BASE_URL}/uapi/overseas-stock/v1/trading/inquire-balance",
            headers=headers, params=params, timeout=10
        )
    data = resp.json()

    result = {
        "stock_usd": 0.0,
        "cash_usd": 0.0,
        "cash_krw": 0.0,
        "tqqq_shares": 0,
        "tqqq_avg": 0.0,
        "tqqq_current": 0.0,
        "tqqq_profit_pct": 0.0,
    }

    # 보유 종목에서 TQQQ 찾기
    for item in data.get("output1", []):
        result["stock_usd"] += float(item.get("evlu_amt", 0) or 0)
        if item.get("ovrs_pdno") == "TQQQ":
            result["tqqq_shares"]     = int(float(item.get("cblc_qty", 0) or 0))
            result["tqqq_avg"]        = float(item.get("pchs_avg_pric", 0) or 0)
            result["tqqq_current"]    = float(item.get("now_pric2", 0) or 0)
            result["tqqq_profit_pct"] = float(item.get("evlu_pfls_rt", 0) or 0)

    # 잔고 요약
    summary = data.get("output2", {})
    if isinstance(summary, list) and len(summary) > 0:
        summary = summary[0]
    result["cash_usd"] = float(summary.get("frcr_dncl_amt_2", 0) or 0)
    result["cash_krw"] = float(summary.get("tot_dncl_amt", 0) or 0)

    return result

# ───────────────────────────────────────────
# 환율 조회 (ExchangeRate-API 무료)
# ───────────────────────────────────────────
async def get_usd_krw() -> float:
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                "https://open.er-api.com/v6/latest/USD", timeout=10
            )
        data = resp.json()
        return float(data["rates"]["KRW"])
    except Exception:
        return 1370.0  # API 실패 시 기본값

# ───────────────────────────────────────────
# 자산 리포트 메시지 빌드
# ───────────────────────────────────────────
async def build_asset_report() -> str:
    now_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M")

    try:
        bal = await get_kis_balance()
        rate = await get_usd_krw()
    except Exception as e:
        return f"⚠️ 자산 조회 실패: {e}\nAPI 키를 확인해주세요."

    stock_usd  = bal["stock_usd"]
    cash_usd   = bal["cash_usd"]
    cash_krw   = bal["cash_krw"]

    stock_krw  = round(stock_usd * rate)
    cash_usd_krw = round(cash_usd * rate)
    cash_krw_usd = round(cash_krw / rate, 2)

    total_usd  = round(stock_usd + cash_usd + cash_krw / rate, 2)
    total_krw  = round(total_usd * rate)

    # 최종 매수 가능액 (보유달러 + 원화환산)
    buyable_usd = round(cash_usd + cash_krw / rate, 2)
    buyable_krw = round(buyable_usd * rate)

    t_shares = bal["tqqq_shares"]
    t_avg    = bal["tqqq_avg"]
    t_cur    = bal["tqqq_current"]
    t_pct    = bal["tqqq_profit_pct"]
    t_eval   = round(t_cur * t_shares, 2)

    profit_sign = "+" if t_pct >= 0 else ""

    msg = f"""
🏦 <b>[JUN님 실시간 자산 리포트]</b>
📅 일시: {now_kst} KST
────────────────
💎 <b>총 자산 (주식+현금)</b>
 🇺🇸 달러 환산: <b>${total_usd:,.2f}</b>
 🇰🇷 원화 환산: <b>{total_krw:,}원</b>
────────────────
📊 <b>자산 구성</b> (적용 환율: {rate:,.0f}원)
 • 주식 평가금: <b>${stock_usd:,.2f}</b> ({stock_krw:,}원)
 • 보유 달러: <b>${cash_usd:,.2f}</b> ({cash_usd_krw:,}원)
 • 보유 원화: <b>{cash_krw:,.0f}원</b> (${cash_krw_usd:,.2f})
────────────────
🚀 <b>최종 매수 가능액</b>
 ➔ <b>${buyable_usd:,.2f}</b> ({buyable_krw:,}원)
────────────────
📈 <b>TQQQ</b>: {t_shares}주
 • 평단 <b>${t_avg:.2f}</b> / 현재가 <b>${t_cur:.2f}</b>
 • 수익률: <b>{profit_sign}{t_pct:.2f}%</b>
 • 평가금: <b>${t_eval:,.2f}</b>
"""
    return msg.strip()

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
# 매수 플랜 계산
# ───────────────────────────────────────────
def calc_orders(data: dict) -> dict:
    avg  = data["avg_price"]
    unit = data["round_unit"]
    half = unit / 2

    return {
        "avg": avg,
        "limit_buy_price":  round(avg, 2),
        "limit_buy_shares": max(1, int(half / avg)),
        "loc_price":        round(avg * 1.12, 2),
        "loc_shares":       max(1, int(half / (avg * 1.12))),
        "sell_price":       round(avg * 1.10, 2),
        "shares":           data["shares"],
        "current_round":    data["current_round"],
        "total_invested":   data["total_invested"],
        "total_budget":     data["total_budget"],
    }

# ───────────────────────────────────────────
# 체크리스트 메시지
# ───────────────────────────────────────────
def build_checklist(o: dict) -> str:
    now_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    remaining = 40 - o["current_round"] + 1
    progress  = round((o["total_invested"] / o["total_budget"]) * 100, 1)

    return f"""
📊 <b>TQQQ 무한매수법 — {now_kst} KST</b>
━━━━━━━━━━━━━━━━━━━━
📌 <b>현황</b>
  • 현재 회차: {o['current_round']}회차
  • 현재 평단가: <b>${o['avg']:.2f}</b>
  • 보유 주수: {o['shares']}주
  • 총 투자금: ${o['total_invested']:.2f} / ${o['total_budget']:.2f} ({progress}%)
  • 남은 회차: {remaining}회차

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
□ 평단가 업데이트 필요 시 /update 입력
□ ① 평단가 지정가 매수 주문 등록
□ ② LOC 큰수 매수 주문 등록
□ ③ 전량 지정가 매도 주문 등록
□ 주문 확인 후 취침 😴

━━━━━━━━━━━━━━━━━━━━
💡 장중 평단가보다 낮으면?
   → $117 전량 실시간 매수 후 /update 로 갱신!
""".strip()

# ───────────────────────────────────────────
# 명령어 처리
# ───────────────────────────────────────────
async def handle_update_command(text: str):
    parts = text.strip().split()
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
    data["avg_price"]     = new_avg
    data["shares"]        = new_shares
    data["current_round"] = new_round
    data["total_invested"]= round(new_avg * new_shares, 2)
    save_data(data)

    await send_message(
        f"✅ <b>업데이트 완료!</b>\n"
        f"  • 새 평단가: <b>${new_avg:.2f}</b>\n"
        f"  • 보유 주수: {new_shares}주\n"
        f"  • 현재 회차: {new_round}회차\n\n"
        f"내일 저녁 7시에 새 플랜으로 알림을 드릴게요 📬"
    )

# ───────────────────────────────────────────
# 텔레그램 폴링
# ───────────────────────────────────────────
last_update_id = 0

async def poll_updates():
    global last_update_id
    url    = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates"
    params = {"timeout": 30, "offset": last_update_id + 1}
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.get(url, params=params, timeout=35)
            data = resp.json()
            for update in data.get("result", []):
                last_update_id = update["update_id"]
                msg  = update.get("message", {})
                text = msg.get("text", "")

                if text.startswith("/update"):
                    await handle_update_command(text)

                elif text.startswith("/status"):
                    d = load_data()
                    o = calc_orders(d)
                    await send_message(build_checklist(o))

                elif text.startswith("/report"):
                    await send_message("⏳ 자산 조회 중...")
                    report = await build_asset_report()
                    await send_message(report)

                elif text.startswith("/start"):
                    await send_message(
                        "👋 <b>TQQQ 무한매수법 봇 v2!</b>\n\n"
                        "📅 스케줄\n"
                        "  • 오전 10시 — 자산 리포트\n"
                        "  • 오후 7시  — 매수 체크리스트\n\n"
                        "📌 <b>명령어</b>\n"
                        "/status — 매수 체크리스트\n"
                        "/report — 실시간 자산 리포트\n"
                        "/update 평단가 주수 회차 — 데이터 갱신\n"
                        "예: <code>/update 57.50 3 3</code>"
                    )
        except Exception as e:
            logging.warning(f"폴링 오류: {e}")

# ───────────────────────────────────────────
# 스케줄 작업
# ───────────────────────────────────────────
async def scheduled_checklist():
    data = load_data()
    o    = calc_orders(data)
    await send_message(build_checklist(o))
    logging.info("✅ 체크리스트 전송 완료")

async def scheduled_report():
    await send_message("⏳ 자산 리포트 조회 중...")
    report = await build_asset_report()
    await send_message(report)
    logging.info("✅ 자산 리포트 전송 완료")

# ───────────────────────────────────────────
# 메인
# ───────────────────────────────────────────
async def main():
    logging.info("🤖 TQQQ 봇 v2 시작")
    await send_message(
        "🤖 <b>TQQQ 무한매수법 봇 v2 시작!</b>\n\n"
        "📅 매일 오전 10시 — 자산 리포트\n"
        "📅 매일 오후 7시  — 매수 체크리스트\n\n"
        "/report 로 지금 바로 자산 확인 가능!"
    )

    scheduler = AsyncIOScheduler(timezone=KST)
    scheduler.add_job(scheduled_report,    "cron", hour=10, minute=0)  # 오전 10시 자산리포트
    scheduler.add_job(scheduled_checklist, "cron", hour=19, minute=0)  # 오후 7시 체크리스트
    scheduler.start()

    while True:
        await poll_updates()
        await asyncio.sleep(2)

if __name__ == "__main__":
    asyncio.run(main())
