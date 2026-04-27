# TQQQ / SOXL Telegram Bot

한국투자증권 해외주식 잔고를 조회하고, 텔레그램으로 자산 리포트와 종목별 체크리스트를 보내는 봇입니다.

## 포함 파일

- `bot.py`: 실행 파일
- `requirements.txt`: Python 의존성
- `Procfile`: 배포용 실행 명령
- `tqqq_data.example.json`: 종목별 상태 예시
- `.gitignore`: Git 제외 목록

## 환경 변수

- `TELEGRAM_TOKEN`
- `CHAT_ID`
- `KIS_APP_KEY`
- `KIS_APP_SECRET`
- `KIS_ACCOUNT_NO`
- `KIS_ACCOUNT_PD` (기본값 `01`)
- `KIS_BASE_URL` (기본값 `https://openapi.koreainvestment.com:9443`)
- `TRACKED_SYMBOLS` (예: `TQQQ,SOXL`)
- `ENABLE_SCHEDULED_ASSET_REPORT` (`true`일 때 오전 10시 자산 리포트 예약)

## 로컬 실행

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
Copy-Item tqqq_data.example.json tqqq_data.json
python bot.py
```

## 텔레그램 명령어

- `/status [종목]`
- `/report`
- `/update 종목 평단가 주수 회차`
- `/myip`
- `/debug`
