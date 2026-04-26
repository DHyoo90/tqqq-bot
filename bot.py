import asyncio
import json
import logging
import os
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytz
from apscheduler.schedulers.asyncio import AsyncIOScheduler


TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("CHAT_ID", "")
ENABLE_SCHEDULED_ASSET_REPORT = os.environ.get("ENABLE_SCHEDULED_ASSET_REPORT", "false").strip().lower() in ("1", "true", "yes", "on")

KIS_APP_KEY = os.environ.get("KIS_APP_KEY", "")
KIS_APP_SECRET = os.environ.get("KIS_APP_SECRET", "")
KIS_ACCOUNT_NO = os.environ.get("KIS_ACCOUNT_NO", "")
KIS_ACCOUNT_PD = os.environ.get("KIS_ACCOUNT_PD", "01")
KIS_BASE_URL = os.environ.get("KIS_BASE_URL", "https://openapi.koreainvestment.com:9443")

PROXY_URL = os.environ.get("QUOTAGUARDSTATIC_URL") or os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY")
if PROXY_URL:
    os.environ.setdefault("HTTP_PROXY", PROXY_URL)
    os.environ.setdefault("HTTPS_PROXY", PROXY_URL)

DATA_FILE = "tqqq_data.json"
TOKEN_FILE = "kis_token.json"
KST = pytz.timezone("Asia/Seoul")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

DEFAULT_DATA = {
    "total_budget": 4680.0,
    "round_unit": 117.0,
    "avg_price": 59.96,
    "shares": 1,
    "current_round": 2,
    "total_invested": 59.96,
}


def load_data() -> dict[str, Any]:
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    save_data(DEFAULT_DATA)
    return DEFAULT_DATA.copy()


def save_data(data: dict[str, Any]) -> None:
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def money(value: float) -> str:
    return f"{value:,.2f}"


def won(value: float) -> str:
    return f"{round(value):,}원"


def mask(value: str, keep: int = 4) -> str:
    if not value:
        return "비어 있음"
    if len(value) <= keep:
        return "*" * len(value)
    return f"{value[:keep]}...{value[-keep:]}"


def compact_api_error(data: dict[str, Any]) -> str:
    code = data.get("msg_cd") or data.get("rt_cd") or data.get("error_code") or "UNKNOWN"
    msg = data.get("msg1") or data.get("error_description") or data.get("error") or str(data)[:500]
    return f"{code}: {msg}"


async def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=20, trust_env=True)


async def get_public_ip() -> str:
    async with await http_client() as client:
        resp = await client.get("https://api.ipify.org?format=json")
        resp.raise_for_status()
        return resp.json().get("ip", "unknown")


async def get_kis_token() -> str:
    if not KIS_APP_KEY or not KIS_APP_SECRET:
        raise RuntimeError("KIS_APP_KEY 또는 KIS_APP_SECRET 환경변수가 비어 있습니다.")

    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            cache = json.load(f)
        expires_at = datetime.fromisoformat(cache["expires_at"])
        if datetime.now() < expires_at and cache.get("access_token"):
            return cache["access_token"]

    payload = {
        "grant_type": "client_credentials",
        "appkey": KIS_APP_KEY,
        "appsecret": KIS_APP_SECRET,
    }
    async with await http_client() as client:
        resp = await client.post(f"{KIS_BASE_URL}/oauth2/tokenP", json=payload)

    try:
        data = resp.json()
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"한투 토큰 응답이 JSON이 아닙니다. HTTP {resp.status_code}") from exc

    if resp.status_code != 200 or "access_token" not in data:
        raise RuntimeError(f"한투 토큰 발급 실패: HTTP {resp.status_code} / {compact_api_error(data)}")

    expires_at = datetime.now() + timedelta(hours=23)
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        json.dump({"access_token": data["access_token"], "expires_at": expires_at.isoformat()}, f)
    return data["access_token"]


def num(value: Any) -> float:
    if value in (None, ""):
        return 0.0
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return 0.0


def first_existing(source: dict[str, Any], keys: list[str]) -> float:
    for key in keys:
        if key in source and source[key] not in (None, ""):
            return num(source[key])
    return 0.0


async def get_kis_balance_raw() -> dict[str, Any]:
    if not KIS_ACCOUNT_NO:
        raise RuntimeError("KIS_ACCOUNT_NO 환경변수가 비어 있습니다. 계좌번호 앞 8자리를 입력하세요.")

    token = await get_kis_token()
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": KIS_APP_KEY,
        "appsecret": KIS_APP_SECRET,
        "tr_id": "TTTS3012R",
        "custtype": "P",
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
    async with await http_client() as client:
        resp = await client.get(
            f"{KIS_BASE_URL}/uapi/overseas-stock/v1/trading/inquire-balance",
            headers=headers,
            params=params,
        )

    try:
        data = resp.json()
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"한투 잔고 응답이 JSON이 아닙니다. HTTP {resp.status_code}") from exc

    if resp.status_code != 200 or str(data.get("rt_cd", "0")) != "0":
        raise RuntimeError(f"한투 잔고 조회 실패: HTTP {resp.status_code} / {compact_api_error(data)}")
    return data


async def get_kis_balance() -> dict[str, float]:
    data = await get_kis_balance_raw()
    result = {
        "stock_usd": 0.0,
        "cash_usd": 0.0,
        "cash_krw": 0.0,
        "tqqq_shares": 0.0,
        "tqqq_avg": 0.0,
        "tqqq_current": 0.0,
        "tqqq_profit_pct": 0.0,
    }

    output1 = data.get("output1") or []
    if isinstance(output1, dict):
        output1 = [output1]

    for item in output1:
        if not isinstance(item, dict):
            continue
        result["stock_usd"] += first_existing(item, ["ovrs_stck_evlu_amt", "evlu_amt", "frcr_evlu_amt2"])
        symbol = item.get("ovrs_pdno") or item.get("pdno") or item.get("ovrs_item_name")
        if symbol == "TQQQ":
            result["tqqq_shares"] = first_existing(item, ["ovrs_cblc_qty", "cblc_qty"])
            result["tqqq_avg"] = first_existing(item, ["pchs_avg_pric", "frcr_pchs_amt1"])
            result["tqqq_current"] = first_existing(item, ["now_pric2", "ovrs_now_pric1"])
            result["tqqq_profit_pct"] = first_existing(item, ["evlu_pfls_rt", "evlu_erng_rt"])

    output2 = data.get("output2") or {}
    if isinstance(output2, list):
        output2 = output2[0] if output2 else {}

    if isinstance(output2, dict):
        result["cash_usd"] = first_existing(
            output2,
            ["frcr_dncl_amt_2", "frcr_buy_amt_smtl", "nxdy_frcr_drwg_psbl_amt", "ord_psbl_cash"],
        )
        result["cash_krw"] = first_existing(output2, ["tot_dncl_amt", "dnca_tot_amt", "krw_dncl_amt"])
        if result["stock_usd"] == 0:
            result["stock_usd"] = first_existing(output2, ["ovrs_stck_evlu_amt", "tot_evlu_pfls_amt"])

    return result


async def get_usd_krw() -> float:
    async with await http_client() as client:
        resp = await client.get("https://open.er-api.com/v6/latest/USD")
        resp.raise_for_status()
    data = resp.json()
    return float(data["rates"]["KRW"])


async def build_asset_report() -> str:
    now_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    bal = await get_kis_balance()
    rate = await get_usd_krw()

    stock_usd = bal["stock_usd"]
    cash_usd = bal["cash_usd"]
    cash_krw = bal["cash_krw"]
    stock_krw = stock_usd * rate
    cash_usd_krw = cash_usd * rate
    cash_krw_usd = cash_krw / rate if rate else 0
    total_usd = stock_usd + cash_usd + cash_krw_usd
    total_krw = total_usd * rate
    buyable_usd = cash_usd + cash_krw_usd
    buyable_krw = buyable_usd * rate
    t_eval = bal["tqqq_current"] * bal["tqqq_shares"]
    sign = "+" if bal["tqqq_profit_pct"] >= 0 else ""

    return f"""
🏦 <b>[DH님 실시간 자산 리포트]</b>
📅 일시: {now_kst} KST
────────────────
💎 <b>총 자산 (주식+현금)</b>
🇺🇸 달러 환산: <b>${money(total_usd)}</b>
🇰🇷 원화 환산: <b>{won(total_krw)}</b>
────────────────
📊 <b>자산 구성</b> (적용 환율: {rate:,.0f}원)
• 주식 평가금: <b>${money(stock_usd)}</b> ({won(stock_krw)})
• 보유 달러: <b>${money(cash_usd)}</b> ({won(cash_usd_krw)})
• 보유 원화: <b>{won(cash_krw)}</b> (${money(cash_krw_usd)})
────────────────
🚀 <b>최종 매수 가능액</b>
➔ <b>${money(buyable_usd)}</b> ({won(buyable_krw)})
────────────────
📈 <b>TQQQ</b>: {bal["tqqq_shares"]:.0f}주
• 평단 <b>${bal["tqqq_avg"]:.2f}</b> / 현재가 <b>${bal["tqqq_current"]:.2f}</b>
• 수익률: <b>{sign}{bal["tqqq_profit_pct"]:.2f}%</b>
• 평가금: <b>${money(t_eval)}</b>
""".strip()


async def build_debug_report() -> str:
    lines = [
        "🧪 <b>봇 진단</b>",
        f"TELEGRAM_TOKEN: {mask(TELEGRAM_TOKEN)}",
        f"CHAT_ID: {CHAT_ID or '비어 있음'}",
        f"KIS_APP_KEY: {mask(KIS_APP_KEY)}",
        f"KIS_APP_SECRET: {mask(KIS_APP_SECRET)}",
        f"KIS_ACCOUNT_NO: {mask(KIS_ACCOUNT_NO)}",
        f"KIS_ACCOUNT_PD: {KIS_ACCOUNT_PD or '비어 있음'}",
        f"프록시 설정: {'있음' if PROXY_URL else '없음'}",
    ]
    try:
        lines.append(f"현재 outbound IP: {await get_public_ip()}")
    except Exception as exc:
        lines.append(f"현재 outbound IP 확인 실패: {exc}")
    try:
        raw = await get_kis_balance_raw()
        output1 = raw.get("output1") or []
        output2 = raw.get("output2") or {}
        lines.append("한투 잔고 API: 성공")
        lines.append(f"보유종목 개수: {len(output1) if isinstance(output1, list) else 1}")
        if isinstance(output2, list):
            output2_keys = list(output2[0].keys())[:12] if output2 else []
        elif isinstance(output2, dict):
            output2_keys = list(output2.keys())[:12]
        else:
            output2_keys = []
        lines.append(f"output2 주요 키: {', '.join(output2_keys) if output2_keys else '없음'}")
    except Exception as exc:
        lines.append(f"한투 잔고 API: 실패")
        lines.append(str(exc))
    return "\n".join(lines)


async def send_message(text: str) -> None:
    if not TELEGRAM_TOKEN or not CHAT_ID:
        logging.error("TELEGRAM_TOKEN 또는 CHAT_ID가 비어 있습니다.")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}
    async with await http_client() as client:
        resp = await client.post(url, json=payload)
        if resp.status_code != 200:
            logging.error("텔레그램 전송 실패: %s", resp.text)


def calc_orders(data: dict[str, Any]) -> dict[str, Any]:
    avg = float(data["avg_price"])
    unit = float(data["round_unit"])
    half = unit / 2
    return {
        "avg": avg,
        "limit_buy_price": round(avg, 2),
        "limit_buy_shares": max(1, int(half / avg)),
        "loc_price": round(avg * 1.12, 2),
        "loc_shares": max(1, int(half / (avg * 1.12))),
        "sell_price": round(avg * 1.10, 2),
        "shares": int(data["shares"]),
        "current_round": int(data["current_round"]),
        "total_invested": float(data["total_invested"]),
        "total_budget": float(data["total_budget"]),
    }


def build_checklist(o: dict[str, Any]) -> str:
    now_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    remaining = max(0, 40 - o["current_round"] + 1)
    progress = round((o["total_invested"] / o["total_budget"]) * 100, 1)
    return f"""
📊 <b>TQQQ 무한매수법 — {now_kst} KST</b>
━━━━━━━━━━━━━━━━━━━━
📌 <b>현황</b>
  • 현재 회차: {o["current_round"]}회차
  • 현재 평단가: <b>${o["avg"]:.2f}</b>
  • 보유 주수: {o["shares"]}주
  • 총 투자금: ${o["total_invested"]:.2f} / ${o["total_budget"]:.2f} ({progress}%)
  • 남은 회차: {remaining}회차
━━━━━━━━━━━━━━━━━━━━
🛒 <b>오늘 매수 주문</b>
① 평단가 지정가 매수 (절반)
   → <b>${o["limit_buy_price"]:.2f}</b> × {o["limit_buy_shares"]}주
② LOC 큰수 매수 (절반, 평단+12%)
   → <b>${o["loc_price"]:.2f}</b> × {o["loc_shares"]}주
━━━━━━━━━━━━━━━━━━━━
💰 <b>오늘 매도 주문</b>
③ 전량 지정가 매도 (평단+10%)
   → <b>${o["sell_price"]:.2f}</b> × {o["shares"]}주 전량
━━━━━━━━━━━━━━━━━━━━
✅ <b>체크리스트</b>
□ 어젯밤 주문 체결 여부 확인
□ 평단가 업데이트 필요 시 /update 입력
□ ① 평단가 지정가 매수 주문 등록
□ ② LOC 큰수 매수 주문 등록
□ ③ 전량 지정가 매도 주문 등록
□ 주문 확인 후 마무리
━━━━━━━━━━━━━━━━━━━━
💡 장중 평단가보다 낮으면?
   → 1회차 금액 전량 실시간 매수 후 /update 로 갱신
""".strip()


async def handle_update_command(text: str) -> None:
    parts = text.strip().split()
    if len(parts) < 4:
        await send_message(
            "⚠️ 사용법: <code>/update 평단가 보유주수 현재회차</code>\n"
            "예: <code>/update 57.50 3 3</code>"
        )
        return
    try:
        new_avg = float(parts[1])
        new_shares = int(float(parts[2]))
        new_round = int(float(parts[3]))
    except ValueError:
        await send_message("⚠️ 숫자를 올바르게 입력해주세요.")
        return

    data = load_data()
    data["avg_price"] = new_avg
    data["shares"] = new_shares
    data["current_round"] = new_round
    data["total_invested"] = round(new_avg * new_shares, 2)
    save_data(data)
    await send_message(
        f"✅ <b>업데이트 완료</b>\n"
        f"• 평단가: <b>${new_avg:.2f}</b>\n"
        f"• 보유 주수: {new_shares}주\n"
        f"• 현재 회차: {new_round}회차"
    )


last_update_id = 0


async def poll_updates() -> None:
    global last_update_id
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates"
    params = {"timeout": 30, "offset": last_update_id + 1}
    async with await http_client() as client:
        try:
            resp = await client.get(url, params=params, timeout=35)
            data = resp.json()
            for update in data.get("result", []):
                last_update_id = int(update["update_id"])
                msg = update.get("message", {})
                text = msg.get("text", "")
                if text.startswith("/update"):
                    await handle_update_command(text)
                elif text.startswith("/status"):
                    await send_message(build_checklist(calc_orders(load_data())))
                elif text.startswith("/report"):
                    await send_message("⏳ 자산 조회 중...")
                    try:
                        await send_message(await build_asset_report())
                    except Exception as exc:
                        await send_message(f"⚠️ 자산 조회 실패\n<code>{exc}</code>\n\n자세한 원인은 /debug 로 확인하세요.")
                elif text.startswith("/myip"):
                    try:
                        await send_message(f"🌐 현재 서버 outbound IP\n<code>{await get_public_ip()}</code>")
                    except Exception as exc:
                        await send_message(f"⚠️ IP 확인 실패\n<code>{exc}</code>")
                elif text.startswith("/debug"):
                    await send_message(await build_debug_report())
                elif text.startswith("/start"):
                    await send_message(
                        "👋 <b>TQQQ 무한매수법 봇 v3</b>\n\n"
                        "📅 매일 오전 10시 — 자산 리포트\n"
                        "📅 매일 오후 7시 — 매수 체크리스트\n\n"
                        "📌 <b>명령어</b>\n"
                        "/status — 매수 체크리스트\n"
                        "/report — 실시간 자산 리포트\n"
                        "/update 평단가 주수 회차 — 데이터 갱신\n"
                        "/myip — 한투에 등록할 서버 IP 확인\n"
                        "/debug — 환경변수/API 진단"
                    )
        except Exception as exc:
            logging.warning("폴링 오류: %s", exc)


async def scheduled_checklist() -> None:
    await send_message(build_checklist(calc_orders(load_data())))
    logging.info("체크리스트 전송 완료")


async def scheduled_report() -> None:
    await send_message("⏳ 자산 리포트 조회 중...")
    try:
        await send_message(await build_asset_report())
    except Exception as exc:
        await send_message(f"⚠️ 자산 리포트 조회 실패\n<code>{exc}</code>\n\n/debug 로 진단해보세요.")
    logging.info("자산 리포트 전송 완료")


async def main() -> None:
    logging.info("TQQQ 봇 v3 시작")
    await send_message(
        "🤖 <b>TQQQ 무한매수법 봇 v3 시작</b>\n\n"
        "먼저 /myip 로 IP를 확인하고 한투 OpenAPI에 등록하세요.\n"
        "그 다음 /debug, /report 순서로 확인하면 됩니다."
    )

    scheduler = AsyncIOScheduler(timezone=KST)
    if ENABLE_SCHEDULED_ASSET_REPORT:
        scheduler.add_job(scheduled_report, "cron", hour=10, minute=0)
    scheduler.add_job(scheduled_checklist, "cron", hour=19, minute=0)
    scheduler.start()

    while True:
        await poll_updates()
        await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main())
