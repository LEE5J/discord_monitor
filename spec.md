# discord_monitor spec

## Rules

1. 주 언어는 Python으로 하고 버전 관리는 `uv`를 사용한다.
2. 브라우저 제어는 Playwright로 진행한다.
3. 분석은 키워드 포함 여부만 사용한다.
4. 알림은 Telegram Bot API를 사용한다.
5. 여러 모니터는 `chat_id 1개 + Discord 링크 1개`로 고정 매핑한다.
