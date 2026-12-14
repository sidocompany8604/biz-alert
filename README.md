# biz-alert

기업마당(bizinfo.go.kr) 지원사업 공고 목록을 깃허브 실행기에서 매일 두 번(한국 시간 00:30, 06:30) 받아 둡니다.
최근 7일 공고를 등록일별 파일 `data/YYYY-MM-DD.json` 에 저장하며, 항목은 id·지원분야·제목·신청기간·소관기관·수행기관·등록일·공고 주소입니다.
수집 코드는 `fetch.py`(파이썬 표준 라이브러리 + curl), 실행 설정은 `.github/workflows/fetch.yml` 입니다.
알림 쪽은 `https://raw.githubusercontent.com/sidocompany8604/biz-alert/main/data/날짜.json` 을 읽어 씁니다.
