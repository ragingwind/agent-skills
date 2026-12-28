---
name: unslop-ui
description: >-
  프론트엔드 페이지, 컴포넌트, 폼, 테이블, 모달, 빈 상태, 스켈레톤, UI 문구를
  만들거나 수정하거나 리뷰할 때 시각적 군더더기, 불필요한 텍스트, 산만한 UI 패턴을
  줄일 때 사용한다.
---

# Unslop UI

UI를 만들거나 수정하거나 리뷰할 때 아래 40가지 규칙과 추가 규칙을 적용한다.

## 1. 컬러 left border를 쓰지 않는다 (No colored left borders)

- 강조용 컬러 left border를 쓰지 않는다.

전: 주문 목록의 행마다 색이 다른 left border가 있다.
후: left border가 없다. 옅은 회색 배경의 행에 상품명, 고객명, 금액, 시간만 있다.

## 2. 불필요한 텍스트를 지운다 (Delete extra text)

- 없어도 사용자가 작업할 수 있는 텍스트는 지운다. 특히 sublabel로 과하게 설명하지 않는다.
- HTML input에는 label 하나만 둔다. sublabel은 오류를 표시할 때만 추가한다.
- 도움이 되지만 부차적인 설명은 tooltip에 넣는다.
- 같은 사실은 한 페이지에 한 번만 표시한다.

전: 내보내기 화면의 제목, 필드, 버튼마다 설명문이 있다("내보낼 계좌를 선택하세요", "이 버튼을 누르면 내보내기가 시작됩니다").
후: 제목, 계좌, 기간, 형식, 내보내기 버튼만 있다.

## 3. 모달을 중첩하지 않는다 (Never nest modals)

- 모달 위에 다른 모달을 열지 않는다. 다른 방식을 찾거나 제안한다.

전: 새 일정, 참석자 추가, 그룹 만들기, 그룹 삭제 확인 모달이 겹쳐 열린다.
후: 새 일정 모달만 열린다. 참석자 필드에 이름을 입력하면 후보 목록이 나오고, 선택한 사람은 필드 안에 chip으로 표시된다.

## 4. 평이한 문구를 쓴다 (Write plain copy)

- 사실을 그대로 쓴다. 슬로건, 재치 있는 제목, "X, not Y" 문구를 쓰지 않는다.
- 한 개념에는 모든 화면에서 같은 용어를 쓴다.

전: "Your files, finally free" / 후: "Files"
전: "Let's go!" / 후: "Upload files"
전: "Room to breathe" / 후: "Storage"
전: "Sleep well tonight" / 후: "Backups"
전: "Better together, not apart" / 후: "Shared folders"
전: "Goodbye, clutter!" / 후: "Deleted files"

## 5. 비평한 뒤 더 지운다 (Critique it, then delete more)

- 결과를 보여주기 전에 화면을 스스로 비평하고 더 지운다.
- 가능한 한 적게 넣는다. 텍스트나 UI로 페이지가 복잡해지지 않게 한다.
- 가치가 낮은 데이터는 지운다. 불필요한 개수와 timestamp, KPI 타일, 비율 막대가 해당한다. 사용자가 조치할 수 있는 데이터는 남긴다.
- 해당하지 않는 섹션은 숨긴다.
- UI를 제거하면 더 이상 쓰지 않는 연결 코드와 죽은 코드도 정리한다.

전: 예약 화면에 환영 문구, 통계 카드, 필터, 예약 경로가 있다.
후: 제목, 예약 추가 버튼, 고객명, 숙소, 날짜만 있다.

## 6. badge는 예외에만 쓴다 (Badges are for exceptions)

- 사용자가 알아차려야 하는 예외에만 badge를 쓴다.
- 기본 상태와 단순 metadata에는 쓰지 않는다.

전: 배송 목록의 모든 행에 "Delivered", "On time", "Delayed" badge가 있다.
후: 지연된 행에만 "Delayed" badge가 있다. 나머지 행은 "Arrives Dec 23" 같은 보조 텍스트로 표시한다.

## 7. layout shift를 만들지 않는다 (No layout shift)

- loading, hover, selected 상태의 공간을 미리 확보한다.
- 선택 시 font weight를 바꾸지 않는다.

전: 사진이 늦게 로드되면서 예약 버튼이 아래로 밀린다.
후: 사진 자리에 같은 크기의 placeholder가 있다. 버튼 위치가 바뀌지 않는다.

## 8. 행 전체를 클릭할 수 있게 한다 (Make the full row clickable)

- 행 전체를 클릭 영역으로 만든다.
- 클릭할 수 있다는 표시는 hover 전에도 보여야 한다.

전: 행 끝의 "View" 링크만 클릭된다.
후: 행 전체가 클릭된다. 행 끝에 chevron이 있고, hover하면 행 전체의 배경색이 바뀐다.

## 9. 실제 앱을 살펴본다 (Study real apps)

- 접근할 수 있으면 Mobbin이나 비슷한 레퍼런스에서 같은 종류의 화면과 모범 사례를 확인한다.
- 여러 실제 앱에 공통된 구성을 찾아 따른다.

전: 결제 화면의 합계가 제목 아래에 있고 주문 버튼과 떨어져 있다.
후: 여러 앱의 공통 구성에 맞춰 합계가 주문 버튼 바로 위에 있다.

## 10. skeleton은 하나만 쓴다 (Use one skeleton)

- 최종 레이아웃과 같은 skeleton 하나만 쓴다. 여러 skeleton을 차례로 표시하지 않는다.
- 로딩 중에 empty state를 표시하지 않는다.
- CTA가 있는 empty state는 사용자가 빠진 데이터를 추가할 수 있을 때만 표시한다.

전: 카드 격자 skeleton, "No messages yet", 가로 막대 skeleton, 실제 목록이 차례로 표시된다.
후: 실제 목록과 모양이 같은 skeleton 하나가 표시된 뒤 실제 목록으로 바뀐다.

## 11. glow와 gradient를 쓰지 않는다 (No glows or gradients)

- 텍스트, 카드, 버튼에 glow와 gradient를 쓰지 않는다. 단색을 쓴다.

전: 요금제 화면의 제목, 가격 카드, 버튼에 보라색 gradient와 glow가 있다.
후: 제목은 검은색, 가격 카드는 옅은 회색, 버튼은 검은색 단색이다.

## 12. emoji를 아이콘으로 쓰지 않는다 (Emoji are not icons)

- emoji 대신 같은 스타일의 아이콘 세트를 쓴다.
- 항목의 뜻과 맞는 아이콘을 고른다. 장식용 아이콘을 쓰지 않는다.

전: 메뉴에 돈주머니, 로켓, 불꽃, 폭죽 emoji가 있다.
후: 예산은 지갑, 저축 목표는 깃발, 청구서는 영수증, 공유는 사람 아이콘을 쓴다. 모두 같은 선 스타일이다.

## 13. 가짜 live 점을 쓰지 않는다 (No fake live dots)

- 깜빡이는 점은 지금 실제로 진행 중인 항목에만 쓴다. 장식으로 쓰지 않는다.

전: 통화 목록의 제목 옆에 "Live" badge가 있고, 예정된 통화를 포함한 모든 행에 초록색 점이 깜빡인다.
후: "Live" badge가 없다. 진행 중인 통화 한 행에만 초록색 점이 있다.

## 14. eyebrow label을 쓰지 않는다 (No eyebrow labels)

- 제목 위에 작은 label을 붙이지 않는다.
- 전체 대문자와 0을 붙인 번호("01", "02")를 쓰지 않는다.

전: 제목 위에 "POTTERY, REIMAGINED" label이 있다.
후: 제목 "Learn to throw a pot in six weeks"부터 시작한다.

## 15. scrollbar를 고친다 (Fix your scrollbar)

- 스크롤 영역에 폭이 넓은 기본 scrollbar를 그대로 두지 않는다. 얇은 scrollbar를 쓴다.
- scrollbar가 나타날 때 콘텐츠 너비가 바뀌지 않게 한다.

전: 목록을 펼치면 화살표가 있는 넓은 scrollbar가 나타나고 콘텐츠가 왼쪽으로 밀린다.
후: 얇은 scrollbar가 콘텐츠 옆 여백에 나타난다. 콘텐츠 위치가 바뀌지 않는다.

## 16. 버튼에 동작을 쓴다 (Buttons name the action)

- 버튼에는 누르면 일어나는 정확한 동작을 쓴다. "Submit", "OK", "Confirm"만 쓰지 않는다.

전: "Submit" / 후: "Send invite"
전: "OK" / 후: "Create term"
전: "Confirm" / 후: "Archive class"

## 17. font size를 적게 쓴다 (Use fewer font sizes)

- 한 화면의 font size를 3개 정도로 제한한다. 같은 역할의 텍스트는 같은 크기로 쓴다.
- 중요도 차이는 굵기와 색으로 나타낸다.

전: 예약 카드의 텍스트 7줄이 모두 다른 크기이다.
후: 제목, 주요 정보(날짜, 장소, 가격), 보조 정보(시간, 주소, 안내)의 3개 크기만 쓴다.

## 18. 특이한 문자를 쓰지 않는다 (Avoid unusual characters)

- `¶`, `§` 같은 기호를 장식이나 번호에 쓰지 않는다.
- em dash와 말줄임표로 문장을 잇지 않는다. 쉼표나 접속사를 쓴다.
- UI 문구에서 UI 이름을 따옴표로 감싸지 않는다.
- 단어를 구분 문자로 잇지 않는다(`word · word`, `a | b`). 내용에 맞는 레이아웃을 쓴다.

전: "¶ Returns" / 후: "Returns"
전: "§ 1 How to send it back" / 후: "How to send it back"
전: "On your card in 3 days — often sooner" / 후: "On your card in 3 days, often sooner"
전: "Write to us… we'll reply today" / 후: "Write to us, and we'll reply today"
전: `Click "Save" to continue` / 후: `Click Save to continue`

## 19. 숫자를 지어내지 않는다 (Don't invent numbers)

- 근거가 없는 고객 수, 가동률, 성능 배수를 쓰지 않는다.
- 숫자 대신 제품이 실제로 하는 일을 보여준다.

전: 제품 소개에 "10,000+ Happy customers", "99.9% Uptime", "10x Faster"가 있다.
후: 제품이 보여주는 재고 목록이 있다("Oat milk, 6 left", "Rye bread, 2 left", "Eggs, Order today").

## 20. 컴포넌트를 재사용한다 (Reuse components)

- 새로 만들기 전에 기존 컴포넌트를 쓴다.
- 같은 종류의 선택에는 같은 control을 쓴다.
- 같은 변경 범위 안의 형제 페이지에 일관되게 적용하고, 범위 밖 형제 페이지에 불일치가 있으면 알린다.

전: 알림 설정의 켜기와 끄기가 행마다 toggle, checkbox, dropdown, segmented control로 다르다.
후: 모든 행이 같은 toggle을 쓴다.

## 21. 사진을 그려서 대신하지 않는다 (Don't draw your photos)

- 사진이 필요한 자리에 gradient나 도형으로 그린 그림을 넣지 않는다.
- 해당 항목을 실제로 보여주는 사진을 쓴다.

전: 숙소 목록의 사진 자리에 해와 언덕을 그린 비슷한 그림이 색만 바뀌어 들어 있다.
후: 아파트 거실, 숲속 통나무집, 호숫가 집의 실제 사진이 있다.

## 22. sparkles 아이콘을 쓰지 않는다 (Never use the sparkles icon)

- AI 기능을 표시하려고 sparkles 아이콘(예: `IconSparkles`)을 붙이지 않는다.
- AI 기능 버튼에는 동작 이름만 쓴다.

전: 메일 화면의 "Summarize", "Improve", "Shorten" 버튼에 모두 sparkles 아이콘이 있다.
후: 아이콘 없이 "Summarize", "Improve", "Shorten"만 있다.

## 23. 날짜와 숫자를 한 가지 형식으로 쓴다 (Write dates and numbers one way)

- 날짜 형식을 하나로 통일한다.
- 금액의 통화 기호 위치, 천 단위 구분, 소수점 자릿수를 통일한다.

전: 날짜가 "Jan 4, 2027", "01/05/27", "2027-01-06", "7th of January", "Friday"로 섞여 있다.
후: "Jan 4, 2027", "Jan 5, 2027", "Jan 6, 2027", "Jan 7, 2027", "Jan 8, 2027"

전: 금액이 "$1,250.00", "980 USD", "$1.4k", "2310$", "$ 615"로 섞여 있다.
후: "$1,250.00", "$980.00", "$1,400.00", "$2,310.00", "$615.00"

## 24. 색은 의미가 있을 때만 쓴다 (Use color only for meaning)

- 항목을 꾸미거나 구분하려고 색을 쓰지 않는다.
- 사용자가 알아차려야 하는 상태에만 색을 쓴다.

전: 식물 목록의 아이콘, 위치, 물 주는 날이 행마다 다른 색이다. 추가 버튼은 보라색이다.
후: 오늘 물을 줘야 하는 행의 "Water today"만 빨간색이다. 나머지는 검은색과 회색이다.

## 25. hover한 행을 강조한다 (Highlight rows on hover)

- 클릭할 수 있는 행에 hover하면 행 전체의 배경색을 바꾼다.

전: 예약 목록에서 행 위에 커서를 올려도 변화가 없다.
후: 커서가 있는 행 전체의 배경이 옅은 회색으로 바뀐다.

## 26. primary 버튼은 하나만 둔다 (One primary button)

- 화면에서 가장 중요한 동작 하나만 배경색을 채운 primary 버튼으로 만든다.
- 나머지 버튼은 옅은 배경의 secondary 버튼으로 만든다.

전: 청구서 화면의 "Edit", "Download", "Duplicate", "Send invoice"가 모두 검은색 버튼이다.
후: "Send invoice"만 검은색이고 더 넓다. 나머지 3개는 옅은 회색이다.

## 27. AI가 자주 쓰는 단어를 지운다 (Delete AI words)

- "seamlessly", "effortless", "unlock", "supercharge", "elevate", "game-changing", "cutting-edge" 같은 단어를 지운다.
- 지운 뒤 남은 기능 이름과 사실만 쓴다.

전: "Seamlessly plan the week" / 후: "Plan the week"
전: "Unlock effortless shift swaps" / 후: "Shift swaps"
전: "Staff trade shifts in a game-changing way" / 후: "Staff trade shifts"
전: "Supercharge your time off" / 후: "Time off"
전: "Approve requests seamlessly from your phone" / 후: "Approve requests from your phone"
전: "Elevate your payroll" / 후: "Payroll"
전: "Export hours with cutting-edge precision" / 후: "Export hours"

## 28. border를 적게 쓴다 (Use fewer borders)

- border 안에 border를 넣지 않는다.
- 그룹은 제목과 간격으로 구분한다.

전: 계정 화면의 전체 영역, 그룹, 행, 값에 모두 border가 있어 4겹이다.
후: border가 없다. "Plan"과 "Last bill" 그룹을 제목과 간격으로 구분한다.

## 29. 모든 페이지의 너비를 같게 한다 (Keep every page the same width)

- 프로젝트의 공용 page container를 써서 모든 페이지의 콘텐츠를 같은 너비와 같은 시작 위치에 둔다.
- tab을 바꿔도 콘텐츠의 좌우 위치가 움직이지 않게 한다.

전: "Overview", "Cards", "Settings" tab의 콘텐츠 너비가 모두 다르다.
후: 세 tab의 콘텐츠 너비와 좌우 위치가 같다.

## 30. 모든 요소를 정확히 정렬한다 (Align everything exactly)

- 제목, label, 입력 필드, 버튼의 왼쪽 끝을 같은 선에 맞춘다.
- 입력 필드와 나란히 있는 control의 너비와 높이를 같게 한다.

전: 고객 추가 form의 제목, 입력 필드, 버튼의 왼쪽 위치가 조금씩 다르다. 입력 필드의 너비와 높이도 다르다.
후: 모든 요소의 왼쪽 끝이 같은 선에 있다. 입력 필드의 크기가 모두 같다.

## 31. 모든 화면을 하나의 앱처럼 만든다 (Make it feel like one app)

- 화면마다 제목의 위치와 크기, 행 간격, 버튼의 위치와 크기와 모서리를 같게 한다.
- 시간 형식, 대소문자, 버튼 이름의 형식도 모든 화면에서 같게 한다.

전: "Classes", "Bookings", "My Profile" 화면의 제목 정렬과 크기, 버튼 모양과 위치가 모두 다르다. 시간은 "18:00"과 "6:00 PM"이 섞여 있다. 버튼은 "Book Class", "Add booking", "Edit"이다.
후: 세 화면의 제목, 행, 버튼이 같은 위치와 크기에 있다. 시간은 모두 "6:00 PM" 형식이다. 제목은 "Classes", "Bookings", "Profile"이고, 버튼은 "Book class", "Add booking", "Edit profile"이다.

## 32. 당연한 결과에 toast를 띄우지 않는다 (No toast for the obvious)

- 화면에서 결과를 바로 볼 수 있는 동작에는 성공 toast를 띄우지 않는다.

전: 설정 toggle을 켤 때마다 "Success! Setting updated successfully." toast가 나타나 쌓이고 다른 설정을 가린다.
후: toggle의 상태만 바뀐다. toast가 없다.

## 33. 무엇이 잘못됐는지 말한다 (Say what went wrong)

- 오류 메시지에 원인과 해결 방법을 쓴다. "Something went wrong"만 쓰지 않는다.
- 문제가 있는 항목을 표시한다.
- 버튼에는 문제를 해결하는 동작을 쓴다.

전: "Oops! Something went wrong. Please try again later." 버튼은 "Try again"이다.
후: "Your card expired in November. Pay with another card." 만료된 카드의 테두리와 만료일이 빨간색이다. 버튼은 "Change card"이다.

## 34. 숫자를 자릿수에 맞춰 정렬한다 (Line up your numbers)

- 세로로 나열한 숫자는 오른쪽 정렬한다.
- 모든 숫자의 폭이 같은 tabular numerals를 쓴다.
- 소수점 자릿수를 같게 한다.

전: 청구 금액이 왼쪽 정렬되어 있고 숫자마다 폭이 다르다. 소수점과 자릿수의 위치가 맞지 않는다.
후: 금액이 오른쪽 정렬되어 있고 숫자 폭이 같다. 합계를 포함한 모든 행의 소수점과 자릿수가 세로로 맞는다.

## 35. 버튼에 화살표를 붙이지 않는다 (No arrows on buttons)

- 버튼 이름 뒤에 장식용 화살표를 붙이지 않는다.
- 외부 사이트로 이동하는 항목은 버튼 대신 링크로 만들고 외부 링크 아이콘을 붙인다.
- 상세 화면으로 이동하는 행의 chevron은 유지한다.

전: "Book now →", "Get a quote →", "Visit our shop →" 버튼이 있다.
후: "Book now"와 "Get a quote"는 화살표 없는 버튼이다. "Visit our shop"은 외부 링크 아이콘이 있는 밑줄 링크이다.

## 36. 고객이 아는 단어를 쓴다 (Use words customers know)

- 내부 용어, 코드베이스 정보, 기기 코드명, 기술 용어 대신 고객이 쓰는 단어를 쓴다.
- 상태는 고객이 이해하고 조치할 수 있는 말로 쓴다.

전: "Unit-01" / 후: "Living room vacuum"
전: "Umbilical cable: DISCONNECTED" / 후: "Charger: Unplugged"
전: "Internal battery: 04:58" / 후: "Battery: 5 minutes left"
전: "A.T. Field: DETECTED" / 후: "Blocked by: A chair"
전: "Initiate retrieval" / 후: "Send home"

## 37. 격자 배경을 쓰지 않는다 (No grid backgrounds)

- 화면 배경에 장식용 격자선을 넣지 않는다.

전: 소개 화면의 제목과 버튼 뒤에 옅은 격자선이 있다.
후: 배경이 흰색 단색이다.

## 38. 모든 요소에 fade-in을 넣지 않는다 (Stop fading everything in)

- 스크롤할 때 콘텐츠가 서서히 나타나게 하지 않는다.
- 스크롤한 위치의 콘텐츠는 바로 보여야 한다.

전: 아래로 스크롤하면 빈 화면이 먼저 보이고 상영 목록과 가격이 서서히 나타난다.
후: 스크롤하는 동안에도 상영 목록과 가격이 바로 보인다.

## 39. 실제 순서가 있는 단계에만 번호를 붙인다 (Number only real steps)

- 순서대로 진행하는 단계에만 번호를 붙인다.
- 순서가 없는 특징이나 장점 목록에는 번호를 붙이지 않는다.

전: 장점 목록 "Careful packing", "Free storage", "Weekend moves"에 "01", "02", "03"이 있다.
후: 장점 목록에는 번호가 없다. 이용 순서인 "Pick a date", "Pack your boxes", "We carry them"에만 1, 2, 3이 있다.

## 40. 안쪽과 바깥쪽 모서리를 맞춘다 (Match nested corners)

- 안쪽 요소의 radius를 바깥쪽 요소의 radius와 간격에 맞춘다. 안쪽 radius는 바깥쪽 radius에서 둘 사이의 간격을 뺀 값으로 한다.
- 같은 container 안의 요소는 같은 radius를 쓴다.

전: 모서리가 둥근 카드 안에서 사진과 "Ask a question" 버튼은 모서리가 각지고, "Book cabin" 버튼은 지나치게 둥글다.
후: 사진과 두 버튼의 radius가 같고, 카드 모서리의 곡선과 나란하다.

## 추가 규칙

### 레이아웃

- 관련된 항목은 가까이 두고, 그룹 사이에는 더 큰 간격을 둔다.
- control은 그것이 바꾸는 대상 옆에 둔다.
- 14인치 노트북에서 스크롤 없이 주요 콘텐츠가 보이게 한다. 좁은 너비도 확인한다.
- view마다 가장 눈에 띄는 요소를 하나만 둔다. 페이지는 단순하되 밋밋하지 않게 한다.
- 줄바꿈이나 말줄임 전에 사용 가능한 너비를 먼저 쓴다. 텍스트에 별도의 max width를 추가하지 않는다.

### 시각 요소

- 브랜드, dependency, integration은 가능하면 글자 대신 로고로 표시한다.
- monospace는 코드, 명령어, ID와 기존 디자인 시스템이 button, badge에 명시적으로 지정한 경우에만 쓴다. dropdown과 menu 옵션에는 본문 글꼴을 쓴다.
- 차트는 직선과 사각형 mark로 그린다. 단독 점은 항상 표시한다.

### 동작

- 요약을 먼저 표시한다. 긴 목록은 일부만 표시하고 "Show more"를 둔다.
- tab과 filter 상태를 URL에 저장한다. 공유와 새로고침 후에도 유지되어야 한다.

### 작업 과정

- 큰 재설계는 디자인 도구(Paper, Figma, Subframe)나 와이어프레임과 목업으로 구조가 다른 안을 3개 정도 먼저 제안한다. 사용자가 방향을 고를 때까지 프로덕션 코드를 작성하지 않는다.
