# Kiến trúc hệ thống esign (As-Is Architecture)

> **Phạm vi tài liệu:** Tài liệu mô tả kiến trúc hiện tại của ứng dụng ký số nội bộ `esign` dựa trên việc đọc mã nguồn cục bộ tại nhánh `master` (commit `eea82b4`, đồng bộ `origin/master`; working copy có thay đổi chưa commit tại `README_DEPLOY.md`).
> **Quy ước trạng thái:** **`ĐÃ CÓ CODE`** (đã cài đặt trong repo cục bộ) · **`ĐÃ CÓ CODE NHƯNG CHƯA DEPLOY`** · **`CHỈ MỚI LÀ KẾ HOẠCH`** · **`KHÔNG XÁC ĐỊNH`** (không có bằng chứng trong repo cục bộ).
> **Lưu ý môi trường `tecco1`:** Không có quyền truy cập SSH/runtime tới server `tecco1` (`/opt/esign-app/esign`), do đó phiên bản thực tế đang chạy và cấu hình `.env`/`secrets/` trên `tecco1` được đánh dấu **`KHÔNG XÁC ĐỊNH`**.

---

## 1. Tổng quan

### 1.1. Mục đích hệ thống và nhóm người dùng

`esign` là hệ thống **ký số PDF nội bộ tự host (on-premise)** theo chuẩn **PAdES** (`B-B`, `B-T`, `B-LT`), tích hợp trọn bộ: PKI nội bộ 2 tầng (Root CA offline + Intermediate CA), Timestamp Authority (RFC 3161), sandbox chuyển đổi Office sang PDF (LibreOffice headless), Web SPA, luồng ký tuần tự/song song (W1–W4) và Workflow Engine tổng quát (W5–W8). Cấu hình mặc định hướng tới tổ chức `Tecco1` (`.env.example`, `docker-compose.yml`, 5 template quy trình ngành tư vấn giao thông trong `backend/app/wf_templates.py`).

| Cấp độ | Định danh / Trường DB | Vai trò / Quyền hạn thực tế | Bằng chứng mã nguồn |
| --- | --- | --- | --- |
| Hệ thống (`users.role`) | `admin` | Quản trị user, cert, CA, audit log (chỉ đọc), cấu hình/test SMTP; tạo workflow W5–W8 và xem/hủy mọi `Document` W1–W4 độc lập. **Không** tự động thấy nội dung `Task` W5–W8 nếu không có `WorkflowRole` hoặc tham gia task. | `backend/app/deps.py::require_admin`, `backend/app/routes_admin.py`, `backend/app/routes_workflow.py::_can_view_document`, `backend/app/wf_engine.py::visible_task_clause` |
| Hệ thống (`users.role`) | `user` | Ký lẻ PDF, tạo/tham gia luồng ký W1–W4, xác minh PDF, quản lý preset/PIN/mật khẩu, tham gia workflow W5–W8 theo vai trò được gán. | `backend/app/routes_files.py`, `backend/app/routes_auth.py` |
| Quy trình W5–W8 (`workflow_roles.role`) | `admin` | Toàn quyền trên workflow: sửa cấu trúc, quản lý thành viên/vai trò, đóng/mở/clone/save-as-template, tạo/sửa/hủy/archive task, xem mọi task của workflow. | `backend/app/wf_engine.py::can_manage_workflow`, `backend/app/routes_wfengine.py` |
| Quy trình W5–W8 (`workflow_roles.role`) | `supervisor` | Xem cấu trúc workflow, danh sách roles và **mọi task** của workflow (kể cả `followers_only`), nhưng **chỉ đọc** (bị chặn `403` khi sửa cấu trúc/task). | `backend/app/wf_engine.py::visible_task_clause`, `backend/app/routes_wfengine.py::_workflow_detail` |
| Quy trình W5–W8 (`workflow_roles.role`) | `creator` | Tạo task mới trong workflow (`POST /api/workflows/{id}/tasks`) và sửa/hủy/archive/thêm follower trên task do mình tạo. | `backend/app/routes_wfengine.py::post_task`, `_require_task_privilege` |
| Quy trình W5–W8 (`workflow_roles.role`) | `viewer` | Xem cấu trúc workflow; xem được mọi task của workflow nếu `workflows.visibility == "all_visible"`. | `backend/app/wf_engine.py::can_see_workflow`, `visible_task_clause` |
| Thực thi bước/việc | `step_assignees` (W1–W4), `stage_members` (W5–W8), `task_followers` | Thực hiện ký/duyệt/hoàn thành/từ chối bước được giao (`todos`) hoặc theo dõi task. | `backend/app/models.py`, `backend/app/wf_engine.py` |

### 1.2. Danh sách Milestone và trạng thái

| Milestone | Nội dung chính | Trạng thái trong mã nguồn | Trạng thái deploy trên `tecco1` | Bằng chứng chính |
| --- | --- | --- | --- | --- |
| **M1** | PKI nội bộ: Root CA (20y), Intermediate CA (10y), TSA cert, CRL (`int.crl`/`root.crl`), RFC 3161 TSA server. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `pki/ca.sh`, `pki/openssl.cnf`, `pki/tsa_server.py` |
| **M2** | Lõi ký/xác minh PAdES (`pyHanko`), 3 chế độ hiển thị (`text`/`image`/`both`), Reason bảo vệ, timestamp, ký nối tiếp. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `signer/esign_core.py`, `signer/sign.py`, `signer/verify.py` |
| **M3** | Converter Office (`.docx/.doc/.xlsx/.pptx`) → PDF bằng LibreOffice headless sandbox + chặn XXE/Zip Slip/Zip Bomb/OLE/Macro. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `converter/worker.py`, `converter/server.py`, `converter/convert.py` |
| **M4** | Backend FastAPI, Auth Argon2id + TOTP 2FA bắt buộc, `signer` HTTP service cô lập, `audit_logs` append-only, Cleanup thread. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `backend/app/*`, `signer/service.py` |
| **M5** | Frontend React/Vite SPA, `pdfjs-dist` xem trước + kéo thả khung ký sai số `<3pt` (kể cả xoay/CropBox), Playwright E2E. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `frontend/src/*`, `backend/tests/test_e2e_playwright.py` |
| **M6** | Caddy HTTPS/HSTS + HTTP `/pki/*.crl`, Trusted Proxy `X-Forwarded-For`, cảnh báo hết hạn PKI, backup/restore mã hóa AES-256. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `docker-compose.yml`, `deploy/caddy/Caddyfile`, `deploy/scripts/*` |
| **W1** | Schema luồng ký (`documents`, `workflow_steps`, `step_assignees`, `document_versions`, `notifications`), migration idempotent, giữ file workflow khỏi cleanup 7 ngày. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `backend/app/models.py`, `backend/app/cleanup.py`, `backend/tests/test_workflow_schema.py` |
| **W2** | API luồng ký nối tiếp/song song (`all`/`any`), khóa đồng thời (`_doc_lock` + `FOR UPDATE`), quản lý version PDF. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `backend/app/routes_workflow.py`, `backend/tests/test_workflow_signing.py` |
| **W3** | Notification in-app + SMTP tùy chọn, từ chối/hủy luồng, Timeline API, môi trường `docker-compose.test.yml` cô lập. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `backend/app/notifications.py`, `routes_notifications.py`, `docker-compose.test.yml` |
| **W4** | Giao diện `WorkflowView`, `WorkflowTimeline`, `NotificationBell`, deep-link `/documents/:uuid`, Playwright E2E luồng ký. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `frontend/src/components/WorkflowView.tsx`, `WorkflowTimeline.tsx`, `NotificationBell.tsx` |
| **Hậu W4** | Internal CA service (`ca/service.py`), PIN ký 6 chữ số (`pin.py`), Onboarding 4 bước bắt buộc (`routes_onboarding.py`), hardening TLS SMTP & Admin test mail (`5fa4373`). | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `ca/service.py`, `backend/app/pin.py`, `routes_onboarding.py`, `notifications.py` |
| **W5** | Backend Workflow Engine tổng quát (`Workflow -> Stage -> Task -> Todo`), form động 7 kiểu, Kanban board API, `/jobs`, CSV export, seed 2 mẫu. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `README_W5.md`, `backend/app/wf_engine.py`, `wf_hooks.py`, `routes_wfengine.py`, `seed_workflows.py` |
| **W6** | Tích hợp bước `sign` & `approve` vào Workflow Engine qua `StageHandler` hooks (`SignStageHandler`, `ApproveStageHandler`). | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `README_W6.md`, `backend/app/wf_signing.py`, `routes_wfengine.py`, `routes_workflow.py` |
| **W7** | Giao diện Frontend Workflow Engine (`/jobs`, `/todos`, `/workflows`, `/workflows/:id`, `/tasks/:id`, `TaskSignPanel`, `SafeHtml`). | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `README_W7.md`, `frontend/src/components/wf/*`, `router.ts`, `wfApi.ts` |
| **W8** | Workflow Builder UI/API, People UI, 5 Built-in Templates, clone/close/reopen/save-as-template, quy tắc bảo vệ dữ liệu lịch sử. | **`ĐÃ CÓ CODE`** | **`KHÔNG XÁC ĐỊNH`** | `README_W8.md`, `backend/app/wf_builder.py`, `wf_templates.py`, `WorkflowBuilderView.tsx`, `WorkflowPeopleView.tsx` |
| **Tồn đọng** | Pháp chế duyệt điều khoản (`1.0-draft`); tối ưu đếm stats ở `/api/workflows`, lọc server-side `creator_id`/`assignee_id` ở `/api/jobs`, nhiều file đính kèm ngoài `tasks.document_id`. | **`CHỈ MỚI LÀ KẾ HOẠCH`** | - | `backend/app/terms_agreement.md`, `README_W7.md` (mục 3) |

> **Ghi chú về W5–W8:** Toàn bộ code backend/frontend/tests của W5–W8 đã được commit vào repo (`eea82b4`), và `README_DEPLOY.md` đang có bản sửa cục bộ hướng dẫn nâng cấp lên W5–W8. Việc `tecco1` hiện đang ở W4 hay đã kéo `eea82b4` để deploy W5–W8 là **`KHÔNG XÁC ĐỊNH`**.

---

## 2. Stack và triển khai

### 2.1. Ngôn ngữ, framework và thư viện chính

| Thành phần | Base image / Runtime | Thư viện & phiên bản (theo manifest repo) | Bằng chứng |
| --- | --- | --- | --- |
| **Backend API (`api`)** | `python:3.12-slim` | `fastapi>=0.115,<1`, `uvicorn>=0.30,<1` (`--workers 1`), `sqlalchemy>=2.0,<3`, `psycopg[binary]>=3.1,<4`, `argon2-cffi>=23.1`, `pyotp>=2.9`, `cryptography>=42`, `python-multipart>=0.0.9`, `httpx>=0.27`, `pypdf>=4.2`, `pillow>=10.3` | `backend/Dockerfile`, `backend/requirements.txt` |
| **PDF Signer (`signer`)** | `python:3.12-slim` | `pyHanko[opentype,image-support]==0.38.1`, `pyhanko-certvalidator==0.33.0`, `pillow`, font `NotoSans-Regular.ttf` (1000 units/em) | `signer/Dockerfile`, `requirements.txt` |
| **Internal CA (`ca`)** | `python:3.12-slim` | Python stdlib HTTP server (`ThreadingHTTPServer`), `bash`, `openssl`, `cryptography>=42` | `ca/Dockerfile`, `ca/service.py` |
| **Office Converter (`converter`)** | `debian:bookworm-slim` | LibreOffice (`libreoffice-writer`, `calc`, `impress`, `common`), `fonts-noto-core`, `fonts-dejavu`, `fonts-liberation`, `fonts-liberation2`, `fonts-crosextra-carlito`, `fonts-crosextra-caladea`, `NotoSans-Regular.ttf`, `python3` | `converter/Dockerfile` |
| **TSA (`tsa`)** | `debian:bookworm-slim` | `openssl` (`openssl ts -reply`), `python3` (`HTTPServer`) | `deploy/tsa/Dockerfile`, `deploy/tsa/run_tsa.py`, `pki/tsa_server.py` |
| **Database (`db`)** | `postgres:16-alpine` | PostgreSQL 16 (production); hỗ trợ SQLite khi chạy unit/integration test cục bộ | `docker-compose.yml`, `backend/app/models.py::make_engine` |
| **Frontend (`web`)** | Build: `node:24-slim` / Run: `nginx:1.27-alpine` | `react ^18.3.1`, `react-dom ^18.3.1`, `pdfjs-dist ^4.10.38`, `qrcode ^1.5.4`, `typescript ^5.6.3`, `vite ^6.0.3`, `vitest ^2.1.8` | `frontend/Dockerfile`, `frontend/package.json` |
| **Reverse Proxy (`caddy`)** | `caddy:2-alpine` | Caddy 2 (`auto_https disable_redirects`, reverse proxy `/api/*` → `api:8000`, static/SPA → `web:8080`, CRL DER `/pki/*`) | `docker-compose.yml`, `deploy/caddy/Caddyfile` |
| **Test container (`tests`)** | `debian:bookworm-slim` | `pytest`, `pyyaml`, `playwright` + Chromium, `openssl`, `gnupg`, `poppler-utils` (`pdfsig`, `pdftotext`, `pdfimages`) | `deploy/Dockerfile.tests`, `run_tests.sh` |

### 2.2. Kiến trúc mạng và các service trong `docker-compose.yml`

```mermaid
flowchart LR
    Client["Trình duyệt / Máy trạm LAN"] -->|":80 /pki/*.crl & redirect 308"| Caddy["caddy (edge)"]
    Client -->|":443 HTTPS"| Caddy
    Caddy -->|"/* -> :8080"| Web["web nginx:1.27-alpine (edge)"]
    Caddy -->|"/api/* -> :8000"| Api["api FastAPI UID 10004 (edge, internal)"]
    Api -->|"TCP :5432"| Db["db postgres:16-alpine (internal)"]
    Api -->|"HTTP :8001"| Conv["converter LibreOffice UID 10001 (internal)"]
    Api -->|"HTTP :9000 + X-Signer-Token"| Signer["signer pyHanko UID 10002 (internal)"]
    Api -->|"HTTP :9001 + X-CA-Token"| Ca["ca OpenSSL UID 10005 (internal)"]
    Signer -->|"HTTP :8318 RFC 3161"| Tsa["tsa OpenSSL UID 10003 (internal)"]
    Api -.->|"SMTP 587/465 TLS (nếu cấu hình)"| Smtp["SMTP Server ngoài"]
```

*Lưu ý mạng:* Trong `docker-compose.yml`, mạng `internal` đặt `internal: true` (cô lập Internet hoàn toàn); chỉ `api`, `web`, `caddy` gắn vào mạng `edge`.

| Service | Image / Build | Cổng (Host / Nội bộ) | User & Hardening | Volume & Secrets (chỉ tên, không giá trị) | Biến môi trường quan trọng |
| --- | --- | --- | --- | --- | --- |
| `caddy` | `caddy:2-alpine` | Host `${HTTP_PORT:-80}:80`, `${HTTPS_PORT:-443}:443` | `cap_drop: [ALL]`, `cap_add: [NET_BIND_SERVICE]`, `no-new-privileges:true` | `./deploy/caddy/Caddyfile:ro`, `pki-data/server:/etc/caddy/certs:ro`, `pki-data/public:/srv/pki:ro`, `caddy-data`, `caddy-config` | `HTTP_PORT`, `HTTPS_PORT` |
| `web` | `esign-web:latest` (`frontend/Dockerfile`) | Nội bộ `8080` | `nginx`, `read_only`, `cap_drop: [ALL]`, `tmpfs` `/tmp`, `/var/cache/nginx`, `/var/run/nginx`, `mem_limit: 128m` | Không volume persistent; `nginx.conf` có `client_max_body_size 25m` | - |
| `api` | `esign-api:latest` (`backend/Dockerfile`) | Nội bộ `8000` | `10004:10004`, `read_only`, `cap_drop: [ALL]`, `tmpfs /tmp`, `mem_limit: 512m` | `api-data:/data`; Secrets: `signer_token`, `ca_token`, `totp_enc_key`, `db_password`, `admin_password`, `smtp_pass` | `DATA_DIR`, `DB_HOST/PORT/NAME/USER`, `DB_PASSWORD_FILE`, `CONVERTER_URL`, `SIGNER_URL`, `SIGNER_TOKEN_FILE`, `CA_URL`, `CA_TOKEN_FILE`, `TOTP_ENC_KEY_FILE`, `ADMIN_USERNAME`, `ADMIN_PASSWORD_FILE`, `COOKIE_SECURE`, `TRUST_PROXY`, `TRUSTED_PROXIES`, `WORKFLOW_RETENTION_DAYS`, `SMTP_HOST/PORT/USER/PASS_FILE/FROM/TLS`, `APP_BASE_URL` |
| `db` | `postgres:16-alpine` | Nội bộ `5432` | Default Postgres Alpine (`UID 70`) | `pg-data:/var/lib/postgresql/data`; Secret: `db_password` | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD_FILE` |
| `signer` | `esign-signer:latest` (`signer/Dockerfile`) | Nội bộ `9000` | `10002:10002`, `read_only`, `cap_drop: [ALL]`, `tmpfs /tmp`, `mem_limit: 512m` | `pki-data/issued:/pki/issued:ro`, `pki-data/public:/pki/public:ro`, `pki-data/tsa/tsa.crt:/pki/tsa/tsa.crt:ro`; Secrets: `signer_token`, `p12_passphrase` | `SIGNER_TOKEN_FILE`, `P12_PASSPHRASE_FILE`, `TSA_URL`, `KEYS_DIR`, `PKI_PUBLIC` |
| `ca` | `esign-ca:latest` (`ca/Dockerfile`) | Nội bộ `9001` | `10005:10002`, `read_only`, `cap_drop: [ALL]`, `tmpfs /tmp`, `mem_limit: 256m` | `pki-data/int:/pki/int`, `pki-data/issued:/pki/issued`, `pki-data/public:/pki/public`; Secrets: `ca_token`, `int_passphrase`, `p12_passphrase` | `CA_TOKEN_FILE`, `INT_PASS_FILE`, `P12_PASSPHRASE_FILE`, `PKI_DIR`, `ORG`, `CRL_BASE` |
| `converter` | `esign-converter:latest` (`converter/Dockerfile`) | Nội bộ `8001` | `10001:10001`, `read_only`, `cap_drop: [ALL]`, `tmpfs /tmp`, `mem_limit: 1g`, `cpus: 1.5`, `pids_limit: 128` | Không volume persistent | `PORT=8001`, `CONVERTER_MAX_PARALLEL=2` |
| `tsa` | `esign-tsa:latest` (`deploy/tsa/Dockerfile`) | Nội bộ `8318` | `${TSA_USER:-10003:10003}`, `read_only`, `cap_drop: [ALL]`, `tmpfs /tmp` | `pki-data/tsa:/pki/tsa`, `pki-data/public:/pki/public:ro` | `PKI_DIR=/pki`, `CRL_BASE` |

### 2.3. Build, Deploy, Migration và Kiểm thử

* **Build & Deploy (`README_DEPLOY.md`):**
  1. Khởi tạo PKI bằng `./pki/ca.sh init`, chuyển `root.key` ra lưu trữ offline và `shred -u` khỏi server, cấp cert HTTPS bằng `./pki/ca.sh server ...`, phân quyền UID (`10005`, `10002`, `10003`) cho `pki-data/`.
  2. Tạo 8 file secret trong `secrets/` (`chmod 400`, phân quyền `setfacl` đúng UID container `10004`, `10002`, `10005`, `70`) và cấu hình `.env` từ `.env.example`.
  3. Build & khởi chạy: `docker compose up -d --build` (image `web` tự chạy `npm test && npm run build` bên trong `frontend/Dockerfile`).
  4. Nâng cấp không mất dữ liệu: Backup (`./deploy/scripts/backup.sh` + đóng gói volume `esign_api-data`) → `git pull --ff-only` → `docker compose up -d --build` (tuyệt đối không chạy `docker compose down -v`).
  5. **CI/CD pipeline:** **`KHÔNG XÁC ĐỊNH`** (không có `.github/workflows` hay file cấu hình CI/CD trong repo).
* **Migration & Seed:**
  * Không dùng Alembic. Khi `api` khởi động, `create_app()` (`backend/app/main.py`) gọi `init_db(engine)` (`backend/app/models.py`): chạy `Base.metadata.create_all(engine)` rồi `migrate_db(engine)` (idempotent `ALTER TABLE ... ADD COLUMN`, `CREATE INDEX IF NOT EXISTS`, tạo trigger `audit_logs`).
  * Tự động `bootstrap_admin()` nếu `users` rỗng và `seed_builtin_templates()` (5 template W8) mỗi lần `api` boot.
  * 2 workflow mẫu W5 seed thủ công qua `docker compose exec api python3 -m app.seed_workflows`.
* **Chạy test:**
  * **Môi trường Docker Compose test cô lập (`docker-compose.test.yml`):** Dùng project name `esign-test`, DB Postgres trên `tmpfs`, `api-data` trên `tmpfs`, tạo PKI test mới trong `test-data/` qua `pki-init`, chạy `run_tests.sh` (kiểm tra M1–M3 bằng bash/openssl/poppler + toàn bộ `pytest backend/tests` gồm Playwright Chromium & Caddy HTTPS):
    ```bash
    docker compose -f docker-compose.test.yml --profile test run --rm tests
    docker compose -f docker-compose.test.yml --profile test down -v
    ```
  * **Pytest cục bộ (không có Docker services):** Dùng SQLite tạm + mock/local signer (xem `README_W6.md`, `README_W8.md`), ví dụ:
    ```bash
    pytest backend/tests/test_w6_signing.py backend/tests/test_wfengine.py backend/tests/test_w8_builder_templates.py -v
    ```
  * **Frontend unit test & build:** `cd frontend && npm test && npm run build` (chạy `vitest run`, `tsc -b`, `vite build`).

---

## 3. Cấu trúc mã nguồn

```text
esign/
├── .env.example                 # Mẫu biến môi trường không nhạy cảm
├── docker-compose.yml           # Định nghĩa 8 service production
├── docker-compose.test.yml      # Stack kiểm thử cô lập (esign-test)
├── run_tests.sh                 # Kịch bản nghiệm thu M1-M6 + W1-W8
├── requirements.txt             # Dependencies chung của signer (pyHanko)
├── README*.md                   # Tài liệu triển khai & milestone W5-W8
├── backend/
│   ├── Dockerfile               # Build image API FastAPI (UID 10004)
│   ├── requirements.txt         # Dependencies Python của backend
│   ├── app/                     # Mã nguồn ứng dụng FastAPI (xem bảng dưới)
│   └── tests/                   # 17 file pytest (API, bảo mật, schema, Playwright)
├── ca/
│   ├── Dockerfile               # Build image Internal CA (UID 10005)
│   └── service.py               # HTTP API nội bộ /issue, /revoke, /crl-int
├── converter/
│   ├── Dockerfile               # Build image LibreOffice headless + fonts tiếng Việt
│   ├── worker.py                # Kiểm tra bảo mật Office (XXE, Zip Slip/Bomb, OLE, Macro) & convert
│   ├── server.py                # HTTP service :8001 bọc worker.py
│   ├── convert.py               # Client HTTP hoặc CLI docker run --network none
│   ├── make_samples.py          # Sinh file Office mẫu phục vụ kiểm thử
│   └── test_security.py         # 8 bài kiểm tra chặn tấn công Office
├── deploy/
│   ├── Dockerfile.tests         # Image chạy pytest + Playwright Chromium + poppler
│   ├── caddy/Caddyfile          # Reverse proxy HTTPS :443 và CRL HTTP :80
│   ├── scripts/                 # backup.sh, restore.sh, renew_crl.sh
│   └── tsa/                     # Dockerfile + run_tsa.py cho TSA container
├── pki/
│   ├── ca.sh                    # Script OpenSSL init Root/Int CA, cấp/thu hồi cert, tạo CRL
│   ├── openssl.cnf              # Profile X.509 (v3_root, v3_intermediate, v3_signer, v3_tsa, v3_server) & tsa_config
│   └── tsa_server.py            # HTTP TSA RFC 3161 gọi openssl ts -reply
├── signer/
│   ├── Dockerfile               # Build image Signer (UID 10002)
│   ├── esign_core.py            # Lõi pyHanko ký PAdES (text/image/both) & verify
│   ├── service.py               # HTTP API :9000 (/certs, /status, /sign, /verify) giữ .p12
│   ├── sign.py / verify.py      # CLI ký và xác minh PDF (M2)
│   └── fonts/NotoSans-Regular.ttf
├── frontend/
│   ├── Dockerfile / nginx.conf  # Build Vite SPA & phục vụ tĩnh qua nginx :8080
│   ├── package.json / vite.config.ts / tsconfig.json
│   └── src/                     # React SPA (lib/, components/, components/wf/)
└── test-data/                   # Dữ liệu mẫu & output demo (chỉ dùng cho test)
```

| Module / Package | Vai trò chính |
| --- | --- |
| `backend/app/main.py`, `config.py`, `deps.py` | Khởi tạo FastAPI, middleware `guard` (Origin check, body size limit, security headers), đọc `Settings` ưu tiên `<TÊN>_FILE`, dependency phiên/CSRF/MFA/Onboarding/Admin, `RateLimiter` & proxy IP. |
| `backend/app/models.py` | Định nghĩa 26 bảng SQLAlchemy 2, enum trạng thái, migration idempotent `migrate_db()`, ORM/DB trigger append-only cho `audit_logs`. |
| `backend/app/security.py`, `pin.py`, `audit.py`, `terms.py` | Argon2id password/PIN hashing, TOTP + Fernet `SecretBox`, chính sách & lockout PIN 6 chữ số, helper ghi `audit_logs`, đọc `terms_agreement.md`. |
| `backend/app/services.py`, `storage.py`, `cleanup.py`, `pki_helpers.py`, `signature_image.py` | HTTP client gọi `converter`/`signer`/`ca`, validate PDF/ảnh, lưu file UUID atomic (`0600`), thread dọn file/session hết hạn, xử lý tách nền ảnh chữ ký bằng Pillow. |
| `backend/app/notifications.py`, `routes_notifications.py` | Tạo notification in-app và gửi email SMTP TLS bất đồng bộ (thread nền) kèm cấu hình `APP_BASE_URL`. |
| `backend/app/routes_auth.py`, `routes_onboarding.py`, `routes_admin.py`, `routes_files.py` | API xác thực/2FA/PIN, wizard onboarding 4 bước, quản trị user/cert/CA/SMTP/audit, upload/download/verify/sign lẻ/presets. |
| `backend/app/routes_workflow.py` | API luồng ký tài liệu W1–W4 (`/api/documents/*`, `/api/users/assignable`), khóa `_doc_lock`. |
| `backend/app/wf_engine.py`, `wf_hooks.py`, `wf_signing.py`, `wf_builder.py`, `wf_templates.py`, `routes_wfengine.py`, `html_sanitize.py`, `seed_workflows.py` | Workflow Engine W5–W8: visibility SQL, dynamic form validation, `StageHandler` hooks nối bước `sign`/`approve` với W1–W4, quy tắc sửa cấu trúc W8, 5 built-in templates, HTML sanitizer allowlist, API `/api/workflows*`, `/api/tasks*`, `/api/todos*`, `/api/jobs*`, `/api/templates*`. |
| `frontend/src/lib/*` | `api.ts` (fetch + CSRF in-memory), `wfApi.ts` (API + validate W5–W8), `router.ts` (History API), `coords.ts` (quy đổi viewport ↔ PDF points), `usePolling.ts`. |
| `frontend/src/components/*` | Màn hình W1–W4 & auth: `LoginView`, `OnboardingWizard`, `SignWorkspace`, `WorkflowView`, `WorkflowTimeline`, `DocumentsView`, `VerifyView`, `AccountSettingsView`, `AdminView`, `NotificationBell`, `PdfPreviewBox`, `PinModal`. |
| `frontend/src/components/wf/*` | Màn hình & widget W7–W8: `JobsView`, `TodosView`, `WorkflowsListView`, `WorkflowBoardView`, `WorkflowBuilderView`, `WorkflowPeopleView`, `TaskDetailView`, `TaskSignPanel`, `TemplateGalleryModal`, `StageBuilder`, `FormFieldBuilder`, `RichTextEditor`, `SafeHtml`, `ActivityTimeline`, v.v. |

---

## 4. Mô hình dữ liệu

### 4.1. Sơ đồ ERD toàn bộ 26 bảng (`backend/app/models.py`)

Hệ thống hiện có **26 bảng** trong PostgreSQL (không có bảng cấu hình hệ thống trong DB; cấu hình vận hành đọc từ `.env`, biến môi trường và Docker secrets).

```mermaid
erDiagram
    users ||--o{ users : "manager_user_id (SET NULL)"
    users ||--o| files : "signature_image_file_id"
    users ||--o{ recovery_codes : "user_id"
    users ||--o{ sessions : "user_id"
    users ||--o{ onboarding_otps : "user_id"
    users ||--o{ terms_acceptances : "user_id"
    users ||--o{ user_certificates : "user_id"
    certificates ||--o{ user_certificates : "cert_id"
    users ||--o{ files : "owner_id"
    users ||--o{ sign_jobs : "user_id"
    certificates ||--o{ sign_jobs : "cert_id"
    users ||--o{ signature_presets : "user_id"

    users ||--o{ documents : "creator_id"
    files ||--o{ documents : "original_file_id / current_file_id"
    documents ||--o{ workflow_steps : "document_id"
    users ||--o{ workflow_steps : "assigned_by_id"
    workflow_steps ||--o{ step_assignees : "step_id"
    users ||--o{ step_assignees : "user_id"
    files ||--o{ step_assignees : "signed_file_id"
    sign_jobs ||--o{ step_assignees : "sign_job_id"
    documents ||--o{ document_versions : "document_id"
    files ||--o{ document_versions : "file_id"
    workflow_steps ||--o{ document_versions : "step_id"
    users ||--o{ document_versions : "created_by_id"

    users ||--o{ notifications : "user_id"
    documents ||--o{ notifications : "document_id"
    tasks ||--o{ notifications : "task_id"

    users ||--o{ workflows : "creator_id"
    workflows ||--o{ workflow_roles : "workflow_id"
    users ||--o{ workflow_roles : "user_id"
    workflows ||--o{ workflow_failure_reasons : "workflow_id"
    workflows ||--o{ stages : "workflow_id"
    stages ||--o{ stage_members : "stage_id"
    users ||--o{ stage_members : "user_id"
    workflows ||--o{ form_fields : "workflow_id"
    users ||--o{ templates : "creator_id"

    workflows ||--o{ tasks : "workflow_id"
    stages ||--o{ tasks : "current_stage_id"
    users ||--o{ tasks : "creator_id"
    workflow_failure_reasons ||--o{ tasks : "failure_reason_id"
    documents ||--o{ tasks : "document_id"
    tasks ||--o{ workflow_steps : "task_id"
    tasks ||--o{ task_followers : "task_id"
    users ||--o{ task_followers : "user_id"
    tasks ||--o{ todos : "task_id"
    stages ||--o{ todos : "stage_id"
    users ||--o{ todos : "assignee_id"
    workflow_steps ||--o{ todos : "workflow_step_id"
    step_assignees ||--o{ todos : "step_assignee_id"

    users {
        int id PK
        string username UK
        string display_name
        string email
        string role
        boolean is_active
        string job_title
        string department
        string manager_name
        int manager_user_id FK
        string signature_image_file_id FK
    }
    recovery_codes {
        int id PK
        int user_id FK
        string code_hash
        datetime used_at
    }
    sessions {
        string id PK
        int user_id FK
        string csrf_token
        boolean mfa_verified
        datetime expires_at
    }
    onboarding_otps {
        int id PK
        int user_id FK
        string purpose
        string code_hash
        datetime expires_at
        int attempts
        datetime used_at
    }
    terms_acceptances {
        int id PK
        int user_id FK
        string username
        string terms_version
        string terms_sha256
        datetime accepted_at
        string otp_method
    }
    certificates {
        int id PK
        string key_ref UK
        string subject
        string serial
        string not_after
        boolean active
    }
    user_certificates {
        int user_id PK
        int cert_id PK
    }
    files {
        string id PK
        int owner_id FK
        string original_name
        string kind
        string sha256
        int size
        int pages
        string parent_id
        boolean is_workflow
        datetime expires_at
        datetime deleted_at
    }
    sign_jobs {
        int id PK
        int user_id FK
        string input_file_id
        string output_file_id
        int cert_id FK
        string status
    }
    signature_presets {
        int id PK
        int user_id FK
        string name
        text config_json
    }
    documents {
        string id PK
        string title
        string status
        int creator_id FK
        string original_file_id FK
        string current_file_id FK
        int current_step_order
    }
    workflow_steps {
        int id PK
        string document_id FK
        int step_order
        string mode
        string status
        int assigned_by_id FK
        int task_id FK
    }
    step_assignees {
        int id PK
        int step_id FK
        int user_id FK
        string status
        datetime signed_at
        string remark
        string signed_file_id FK
        int sign_job_id FK
    }
    document_versions {
        int id PK
        string document_id FK
        int version_no
        string file_id FK
        int step_id FK
        int created_by_id FK
        string note
    }
    notifications {
        int id PK
        int user_id FK
        string document_id FK
        int task_id FK
        string kind
        string title
        boolean is_read
    }
    workflows {
        int id PK
        string name
        string slug UK
        string category
        string visibility
        string status
        int creator_id FK
    }
    workflow_roles {
        int workflow_id PK
        int user_id PK
        string role PK
    }
    workflow_failure_reasons {
        int id PK
        int workflow_id FK
        string label
        int order
    }
    stages {
        int id PK
        int workflow_id FK
        int order
        string name
        string type
        int sla_hours
        string assign_mode
        boolean is_active
    }
    stage_members {
        int stage_id PK
        int user_id PK
    }
    form_fields {
        int id PK
        int workflow_id FK
        string label
        string type
        boolean required
        json options
        int order
        boolean is_active
    }
    templates {
        int id PK
        string slug UK
        string name
        string category
        json definition
        boolean is_builtin
        int creator_id FK
    }
    tasks {
        int id PK
        int workflow_id FK
        int current_stage_id FK
        string title
        json labels
        int creator_id FK
        json custom_values
        datetime deadline
        string status
        int failure_reason_id FK
        string document_id FK
        datetime archived_at
    }
    task_followers {
        int task_id PK
        int user_id PK
    }
    todos {
        int id PK
        int task_id FK
        int stage_id FK
        int assignee_id FK
        text result
        datetime deadline
        string status
        int workflow_step_id FK
        int step_assignee_id FK
    }
    audit_logs {
        int id PK
        datetime ts
        int user_id
        string username
        string action
        string status
        string ip
        string file_id
        string document_id
        int task_id
        int workflow_id
        text metadata_json
    }
```

*Ghi chú:* `audit_logs` cố ý **không gắn SQL FK constraint** tới `users`, `files`, `documents`, `tasks`, `workflows` để nhật ký kiểm toán tồn tại bất biến, độc lập với dữ liệu nghiệp vụ (`backend/app/models.py:431`).

### 4.2. Hồ sơ người dùng (`users`) và mô hình tổ chức

Các cột về hồ sơ/tổ chức trên bảng `users` (`backend/app/models.py:55-88`):

| Cột | Kiểu | Bắt buộc ở DB / Onboarding | Mô tả sử dụng hiện tại |
| --- | --- | --- | --- |
| `username` | `String(64)` unique | Bắt buộc | Tên đăng nhập chuẩn hóa chữ thường (`^[a-z0-9][a-z0-9._-]{1,63}$`) |
| `display_name` | `String(120)` | Rỗng lúc tạo / Bắt buộc ở Onboarding B1 | Họ tên hiển thị, dùng làm `CN` khi cấp chứng thư số |
| `email` | `String(255)` nullable | Tùy chọn lúc tạo / Bắt buộc & kiểm tra trùng (case-insensitive ở code) tại Onboarding B1 | Nhận email thông báo và OTP email khi chưa bật TOTP |
| `role` | `String(16)` | Default `"user"` | Vai trò cấp hệ thống: `admin` \| `user` |
| `job_title` | `String(120)` | Default `""` / Bắt buộc ở Onboarding B1 | Chức danh, hiển thị trên topbar và gợi ý vào chữ ký PDF |
| `department` | `String(120)` | Default `""` / Bắt buộc ở Onboarding B1 | Phòng ban dạng chuỗi tự do |
| `manager_name` | `String(120)` | Default `""` / Bắt buộc ở Onboarding B1 | Tên người quản lý trực tiếp dạng chuỗi tự do |
| `manager_user_id` | `Integer` self-FK `users.id` (`SET NULL`) | Nullable, tùy chọn ở Onboarding B1 | ID user quản lý trực tiếp (nếu chọn từ danh sách gợi ý) |
| `signature_image_file_id` | `String(36)` FK `files.id` (`SET NULL`) | Nullable / Bắt buộc ở Onboarding B3 | Ảnh chữ ký mặc định (`kind="image"`) |

Ngoài ra `users` có các cột trạng thái bảo mật/onboarding: `password_hash`, `is_active`, `totp_secret_enc`, `totp_enabled`, `totp_last_step`, `failed_attempts`, `locked_until`, `signing_pin_hash`, `pin_set_at`, `pin_failed_attempts`, `pin_fail_times_json`, `pin_locked_until`, `onboarding_step`, `onboarding_completed_at`, `accepted_terms_version`, `onboarding_otp_verified_at`, `onboarding_otp_session_id`, `created_at`.

**Kết luận về khái niệm tổ chức trong code:**
* **Phòng ban:** **CHỈ CÓ cột text tự do** `users.department`. Không có bảng `departments` hay cây sơ đồ phòng ban. Trong `routes_wfengine.py:1612-1613`, bộ lọc `role=team` trên `/api/jobs` và `/api/todos` chỉ so sánh bằng chuỗi chính xác `User.department == user.department`.
* **Nhóm (Group/Team):** **KHÔNG CÓ** khái niệm hay bảng nhóm người dùng dùng chung. Quyền ở W5–W8 chỉ gán trực tiếp từng `user_id` vào `stage_members` và `workflow_roles`.
* **Quản lý trực tiếp:** **CÓ dữ liệu lưu trữ** (`manager_name` + `manager_user_id`), được thu thập ở Onboarding bước 1 (`routes_onboarding.py:236-322`) và hiển thị tại `AccountSettingsView.tsx:104`, nhưng **CHƯA ĐƯỢC SỬ DỤNG** ở bất kỳ luồng phân quyền, bộ lọc `team`, hay gán người duyệt tự động nào.

### 4.3. Bảo vệ Audit Log Append-Only

* **Bảng được bảo vệ:** **CHỈ DUY NHẤT bảng `audit_logs`** (`backend/app/models.py:436-462, 559-564`). Các bảng lịch sử khác như `terms_acceptances` hay `document_versions` không có DB trigger append-only.
* **Cơ chế 2 lớp:**
  1. **Tầng ORM:** `SQLAlchemy` event listeners `@event.listens_for(AuditLog, "before_update")` và `before_delete` ném `PermissionError("audit_logs chỉ cho phép ghi thêm")`.
  2. **Tầng Database:** `migrate_db()` cài đặt idempotent hàm trigger `audit_logs_append_only()` (PostgreSQL) và 2 trigger `BEFORE UPDATE` / `BEFORE DELETE` (`audit_logs_no_update`, `audit_logs_no_delete`) trên cả PostgreSQL và SQLite. Không có API sửa/xóa `audit_logs`.

---

## 5. Luồng ký PDF (quan trọng nhất)

### 5.1. Sơ đồ tuần tự tổng thể (từ API đến lưu trữ)

Sơ đồ dưới đây mô tả luồng ký tài liệu trong workflow (`POST /api/documents/{doc_id}/sign` hoặc `POST /api/tasks/{task_id}/sign`; luồng ký lẻ `POST /api/sign` tương tự nhưng bỏ qua bước khóa `task`/`doc` và cập nhật `WorkflowStep`/`Todo`).

```mermaid
sequenceDiagram
    autonumber
    actor User as Người ký (Browser SPA)
    participant Caddy as caddy (:443)
    participant Api as api (FastAPI :8000)
    participant DB as db (PostgreSQL)
    participant Signer as signer (:9000)
    participant TSA as tsa (:8318)
    participant FS as Volume api-data (/data/files)

    User->>Caddy: POST /api/documents/{doc_id}/sign (Cookie esign_sid, X-CSRF-Token, JSON + PIN)
    Caddy->>Api: Forward HTTPS -> HTTP + X-Forwarded-For
    Api->>Api: Middleware guard: kiểm tra Origin == Host & body <= 1MB
    Api->>DB: require_mfa: kiểm tra SessionRow, CSRF, TOTP mfa_verified, onboarding_completed
    Api->>Api: rate_limit("sign", user_id, 10/60s)
    Api->>DB: verify_signing_pin: khóa _pin_lock, FOR UPDATE User, argon2id verify PIN 6 số, audit pin_verify_*
    Api->>Api: Lấy task_lock(task_id) (nếu W6) -> _doc_lock(doc_id)
    Api->>DB: SELECT Document FOR UPDATE, kiểm tra WorkflowStep/StepAssignee/StageMember/Todo & Certificate
    Api->>FS: Đọc PDF hiện tại (current_file_id) & ảnh chữ ký (nếu mode=image|both)
    Api->>Api: validate_sign_inputs: inspect_pdf, kiểm tra box nằm trong CropBox/MediaBox trang
    Api->>Signer: POST /sign (Header X-Signer-Token, key_ref, pdf_b64, image_b64, box, page, reason, level)
    Signer->>Signer: Đọc .p12 từ /pki/issued (ro) bằng P12_PASSPHRASE; kiểm tra hạn cert, CRL freshness, revoked serial
    Signer->>TSA: HTTPTimeStamper POST timestamp query (nếu level=B-T hoặc B-LT)
    TSA-->>Signer: RFC 3161 Timestamp Token (tsa.key)
    Signer->>Signer: pyHanko IncrementalPdfFileWriter ký PAdES SHA-256 -> PDF bytes
    Signer-->>Api: 200 OK (application/pdf)
    Api->>FS: store_bytes ghi file UUID mới atomic (.part -> os.replace, mode 0600)
    Api->>DB: Tạo SignJob, DocumentVersion(v+1), cập nhật StepAssignee/WorkflowStep/Document (& complete_todo W6), AuditLog, Notification
    Api-->>Caddy: 200 OK + DocumentDetail (thread nền gửi SMTP nếu cấu hình)
    Caddy-->>User: HTTPS Response
```

### 5.2. Cơ chế kỹ thuật ký và xác minh PDF

* **Thư viện ký & xác minh:** `pyHanko[opentype,image-support]==0.38.1`, `pyhanko-certvalidator==0.33.0`, `Pillow` (`requirements.txt`, `signer/esign_core.py`).
* **Ký nối tiếp (incremental update) nhiều chữ ký:** **CÓ**. Hàm `sign_pdf()` (`signer/esign_core.py:126`) mở PDF bằng `IncrementalPdfFileWriter(buf, strict=False)` để ghi nối tiếp phần cập nhật mà không làm hỏng chữ ký trước. Đã được kiểm thử thực tế với:
  * 2 chữ ký nối tiếp trong `run_tests.sh:37-39` (`test-data/demo-output/multi_out.pdf`).
  * 4 chữ ký nối tiếp + 2 người ký song song ở bước giữa + kiểm tra toàn bộ `v0..v4` bằng `pyHanko` và `poppler` `pdfsig` trong `backend/tests/test_workflow_signing.py::test_w2_e2e_4_signers_real_pyhanko_and_concurrency`.
  * Quy trình 5 bước W6 ký thật `pyHanko` trong `backend/tests/test_w6_signing.py::test_w6_e2e_5_stage_cong_van_den_real_pyhanko`.
* **DocMDP / certification signature:** **KHÔNG DÙNG**. `PdfSignatureMetadata` (`signer/esign_core.py:139-144`) không thiết lập `certify=True` hay `docmdp_permissions`; mọi chữ ký đều là approval signature chuẩn `SigSeedSubFilter.PADES` với `md_algorithm="sha256"`.
* **Chữ ký hiển thị (`_build_style` trong `signer/esign_core.py:76-115`):**
  * Hỗ trợ 3 chế độ: `text` (khung viền `0.8pt` chỉ chữ), `image` (chỉ ảnh, không viền), `both` (ảnh chữ ký thu gọn tối đa 40% chiều rộng ghép vào canvas RGBA trong suốt bên trái, khối chữ nằm bên phải).
  * Font bắt buộc: `signer/fonts/NotoSans-Regular.ttf` (1000 units/em, hỗ trợ đầy đủ tiếng Việt có dấu; ghi chú trong code rằng font 2048 units/em bị giãn chữ gần 2x trên pyHanko 0.38).
  * Các trường hiển thị cấu hình qua `show`: `name` (*Ký bởi*), `title` (*Chức danh*), `date` (*Ngày*), `location` (*Nơi ký*), `reason` (*Nhận xét*). Giá trị `reason` đồng thời được ghi vào `/Reason` của signature dictionary để được bảo vệ toàn vẹn.
  * Ảnh chữ ký đầu vào có thể xử lý qua Pillow (`backend/app/signature_image.py::process_signature_image`) để xóa EXIF, xoay (0/90/180/270°), tách nền trắng thành alpha trong suốt và tự cắt sát nét chữ.
* **Tên field chữ ký:** **KHÔNG hỗ trợ chọn field đặt tên sẵn**. `signer/service.py` không nhận tham số `field_name`; `esign_core.py::sign_pdf` luôn tạo mới `new_field_spec=SigFieldSpec(...)` bắt đầu từ `Signature1`, nếu trùng trong PDF (`fields.enumerate_sig_fields(w)`) tự tăng thành `Signature2`, `Signature3`, ... (`signer/esign_core.py:133-138`).
* **Xác minh chữ ký (`esign_core.py::verify_pdf` & `signer/service.py::do_verify`):**
  * Dùng `validate_pdf_signature(emb, signer_validation_context=vc)` với `ValidationContext` nạp offline `root.crt`, `chain.pem`, `int.crl`, `root.crl` (`allow_fetching=False`, `revocation_mode="require"`).
  * Trả về từng chữ ký: `field`, `signer`, `intact`, `valid`, `trusted`, `revoked`, `signed_at` (từ `timestamp_validity`), `reason`, `modification`, `ok` (`intact and valid and trusted and not revoked`), `summary`.
  * Trước khi ký, `signer/service.py::do_sign` cũng chủ động kiểm tra chứng thư trong hạn hiệu lực, CRL còn hạn (`_check_crl_freshness` từ chối ký nếu `int.crl`/`root.crl` thiếu hoặc `next_update <= now`) và serial chưa có trong CRL (`_revoked_serials`).
* **Timestamp (TSA) & chuẩn PAdES:**
  * **CÓ TSA:** Service `tsa` (`deploy/tsa/run_tsa.py` bọc `pki/tsa_server.py`) lắng nghe cổng `8318` mạng `internal`, dùng `openssl ts -reply -config openssl.cnf -section tsa_config` (SHA-256, policy `1.2.3.4.1`, `ess_cert_id_chain = yes`).
  * Hỗ trợ 3 mức: `B-B` (không TSA), `B-T` (mặc định, có `HTTPTimeStamper`), `B-LT` (`embed_validation_info=True`, nhúng revocation info với `revocation="soft-fail"`). `use_pades_lta=False` (chưa dùng `B-LTA`).
* **Chuỗi chứng thư & CRL:** `pki/ca.sh` tạo `public/chain.pem` (`int.crt` + `root.crt`), nhúng vào `.p12` khi `openssl pkcs12 -export` và vào CMS signature. CRL phân phối dạng DER qua HTTP `http://<host>/pki/int.crl` và `/pki/root.crl` (`deploy/caddy/Caddyfile:7-13`) theo `crlDistributionPoints` trong `pki/openssl.cnf`.

### 5.3. Cơ chế CA nội bộ và quản lý khóa riêng

* **Cấu trúc CA (`pki/ca.sh`, `pki/openssl.cnf`):**
  * **Root CA:** RSA 4096, hiệu lực 20 năm (`7300` ngày), CRL 365 ngày. Tài liệu vận hành (`README_DEPLOY.md`) yêu cầu đưa `root.key` ra USB/kho offline và `shred -u` khỏi server; `docker-compose.yml` không mount `root/` vào bất kỳ container nào.
  * **Intermediate CA:** RSA 4096 (`pathlen:0`), hiệu lực 10 năm (`3650` ngày), CRL 30 ngày (`int.crl`, cron làm mới 7 ngày bằng `deploy/scripts/renew_crl.sh`). Nằm tại `${PKI_HOST_DIR}/int` trên host, chỉ mount vào container `ca`.
  * **TSA cert:** RSA 3072, hiệu lực 5 năm (`1825` ngày), khóa `tsa.key` không mã hóa (quyền `600`, UID `10003`).
  * **Signer cert profile (`v3_signer`):** RSA 3072, `keyUsage = critical,digitalSignature,nonRepudiation`, `extendedKeyUsage = emailProtection,1.2.840.113583.1.1.5` (Adobe Authentic Documents Trust).
* **Thời điểm cấp chứng thư (3 luồng):**
  1. **Thủ công qua CLI + Admin UI:** Chạy `./pki/ca.sh issue <key_ref> "<CN>" <days>` rồi đăng ký trên UI Admin (`POST /api/admin/certificates`).
  2. **Tự động từ Admin UI (`routes_admin.py`):** Khi tạo user kèm `issue_cert=true` (`POST /api/admin/users`) hoặc cấp bổ sung (`POST /api/admin/users/{uid}/issue-certificate`), `api` gọi `POST ca:9001/issue` để sinh và tự gán cho user.
  3. **Tự động khi hoàn tất Onboarding (`routes_onboarding.py:558-564`):** Ở Bước 4 (`POST /api/onboarding/complete`), nếu user chưa có chứng thư active, `api` tự gọi `ca_issue(st, issued_key_ref, cn, 365)`.
* **Nơi lưu khóa riêng người dùng:** Ngay sau khi đóng gói `.p12`, `pki/ca.sh:86` xóa file `.key` rời (`shred -u`). Khóa riêng chỉ tồn tại trong file `${PKI_HOST_DIR}/issued/<key_ref>.p12` (`chmod 640`, owner `10005:10002`), mã hóa bằng **1 passphrase dùng chung** (`secrets/p12_passphrase`), mount `:ro` chỉ vào container `signer`. Container `api` và PostgreSQL không bao giờ giữ khóa riêng hay passphrase (`models.py:110`, `test_architecture.py`).

### 5.4. Lưu trữ file và quản lý phiên bản

* **Thư mục/Volume:** Volume Docker `api-data` → `/data`, file lưu trực tiếp tại `/data/files/<uuid>` (tên file là UUIDv4 để chống path traversal; tên gốc chỉ lưu ở cột `files.original_name`). Quyền thư mục `0700`, file `0600`, ghi atomic qua file `.part` + `os.replace()` (`backend/app/storage.py`).
* **Vòng đời & retention (`backend/app/cleanup.py`):**
  * File ký lẻ (`is_workflow=False`): mặc định xóa sau `RETENTION_DAYS=7` ngày bởi `CleanupThread` (chạy mỗi `3600s`), **trừ** ảnh chữ ký đang gắn tại `users.signature_image_file_id`.
  * File thuộc luồng ký/workflow (`is_workflow=True`): giữ **vĩnh viễn** khi `WORKFLOW_RETENTION_DAYS=0` (mặc định). Nếu đặt `> 0`, chỉ dọn các file thuộc `Document` đã kết thúc quá N ngày.
* **Quản lý phiên bản:** Mỗi `Document` có `original_file_id` và `current_file_id`. Bảng `document_versions` lưu tuyến tính `version_no = 0` (tài liệu gốc) và `version_no = 1, 2, ...` sau mỗi lần ký kèm `file_id`, `step_id`, `created_by_id`, `note` (`routes_workflow.py:415-418, 748-751`). Có API tải riêng từng version (`GET /api/documents/{doc_id}/versions/{version_no}/file` hoặc `?version_no=` trên task).

---

## 6. Workflow hiện có (W1–W4)

### 6.1. Mô hình Step/Assignee và cơ chế xử lý

* **Kiểu gán (`STEP_MODES`):**
  * `all`: Tất cả `step_assignees` trong `WorkflowStep` phải ký thì bước mới hoàn tất (`completed`).
  * `any`: Chỉ cần 1 người ký xong → bước chuyển `completed`, các `step_assignees` còn đang `pending` bị chuyển sang `skipped`.
* **Tuần tự & assign tiếp:** W1–W4 hoạt động theo mô hình **ad-hoc nối tiếp từng bước**. Khi tạo `Document`, người tạo định nghĩa Bước 1 (`step_order=1`). Ở bước hiện tại, người ký cuối cùng (với `mode=all`) hoặc người ký đầu tiên (với `mode=any`) có thể truyền `next_action="assign"` + `next_assignee_ids` hoặc `next_action="complete"` ngay trong `POST /api/documents/{doc_id}/sign`, hoặc gọi riêng `POST /api/documents/{doc_id}/assign` / `/complete` sau khi bước đã `completed`.
* **Khóa khi ký:** `routes_workflow.py` tuần tự hóa mọi thao tác trên cùng tài liệu bằng in-memory lock `_doc_lock(doc_id)` (+ `task_lock(task_id)` nếu gắn W6 để tránh deadlock) kết hợp `SELECT ... FOR UPDATE` trong DB (`_load_locked_doc_and_step`). Hai người cùng `mode=all` ở hai trang/vùng khác nhau ký đồng thời sẽ được tuần tự hóa, người thứ hai ký nối tiếp lên PDF của người thứ nhất nên cả hai chữ ký đều hợp lệ.
* **Từ chối (`reject`) & Hủy (`cancel`):** Cả hai đều bắt buộc nhập **PIN ký 6 chữ số** (`verify_signing_pin`). `reject` bắt buộc có `reason` (`1..500` ký tự) và kết thúc vĩnh viễn toàn bộ luồng (`rejected`). `cancel` chỉ dành cho `creator` hoặc system `admin` khi luồng đang `in_progress`, chuyển `Document` sang `cancelled`.

### 6.2. Máy trạng thái thực tế (`backend/app/models.py:24-27`)

```mermaid
stateDiagram-v2
    [*] --> in_progress : POST /api/documents
    in_progress --> in_progress : sign & assign next step
    in_progress --> completed : sign+complete / POST /complete
    in_progress --> rejected : POST /reject (PIN + reason)
    in_progress --> cancelled : POST /cancel (PIN + creator/admin)
    completed --> [*]
    rejected --> [*]
    cancelled --> [*]
```

| Đối tượng | Enum trong `backend/app/models.py` | Giá trị chính xác |
| --- | --- | --- |
| `Document.status` | `DOC_STATUSES` | `"in_progress"`, `"completed"`, `"rejected"`, `"cancelled"` |
| `WorkflowStep.status` | `STEP_STATUSES` | `"active"`, `"completed"`, `"rejected"`, `"cancelled"` |
| `StepAssignee.status` | `ASSIGNEE_STATUSES` | `"pending"`, `"signed"`, `"rejected"`, `"skipped"` |

### 6.3. Cách tính "ai được thao tác" (kiểm tra quyền ở server)

Toàn bộ quyền kiểm tra tại `backend/app/routes_workflow.py` (không tin trạng thái từ client):

* **Quyền xem (`_can_view_document`, dòng 183–198):** Nếu tài liệu gắn `Task` W5–W6 (`tasks.document_id`), kiểm tra theo `visible_task_clause(user.id)` (system admin không tự thấy nếu không có role). Nếu là tài liệu W1–W4 độc lập: cho phép `user.role == "admin"`, `doc.creator_id == user.id`, hoặc user từng có mặt trong `StepAssignee` của tài liệu; ngược lại trả `404`.
* **Quyền ký (`sign_document`, dòng 614–685 & `can_sign`):** `doc.status == "in_progress"`, `step.status == "active"`, user nằm trong `assignees` của `current_step_order` với `status == "pending"`, có chứng thư được gán & active, và xác thực PIN ký thành công. Nếu gắn W6, kiểm tra thêm user thuộc `stage_members` của `current_stage_id`, có `Todo.status == "doing"`, và chặn `409` nếu truyền `next_action`.
* **Quyền quyết định bước tiếp theo (`_completing_signer_id`, `can_decide_next_on_sign`, `can_assign_or_complete`, dòng 208–266, 325–327):** Chỉ user đã ký làm hoàn tất bước hiện tại (`step.mode == "any"` hoặc là `pending` cuối cùng trong `mode == "all"`) mới được `assign` bước tiếp theo hoặc `complete` tài liệu (chặn `409` nếu tài liệu gắn W6).
* **Quyền từ chối (`reject_document`, `can_reject`):** Tương tự điều kiện `can_sign` + PIN ký + `reason` bắt buộc.
* **Quyền hủy (`cancel_document`, `can_cancel`):** `doc.status == "in_progress"` và (`doc.creator_id == user.id` hoặc `user.role == "admin"`) + PIN ký. Bị chặn `409` nếu tài liệu gắn W6 (phải hủy qua `/api/tasks/{id}/cancel`).

### 6.4. Notification và Timeline API

* **In-app Notification (luôn hoạt động):** Lưu vào bảng `notifications` (`NOTIF_KINDS` gồm 4 loại W1–W4: `assigned`, `completed`, `rejected`, `cancelled` và 6 loại W5–W6: `task_assigned`, `task_completed`, `task_failed`, `task_created`, `task_edited`, `follower_added`). Frontend `NotificationBell.tsx` polling mỗi 25s khi tab đang mở (`useVisibilityPolling`).
* **Email SMTP (tùy chọn):** `backend/app/notifications.py::dispatch_emails` chạy trong `threading.Thread(daemon=True)`, dùng `smtplib.SMTP`/`SMTP_SSL` với `ssl.CERT_REQUIRED`, `check_hostname=True`, TLS tối thiểu 1.2. Cấu hình lấy từ `.env` (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_FROM`, `SMTP_TLS`, `APP_BASE_URL`) và mật khẩu ưu tiên đọc từ `SMTP_PASS_FILE` (`secrets/smtp_pass`). Nếu `SMTP_HOST` trống, hệ thống tự động bỏ qua gửi mail. Admin có panel xem trạng thái & gửi mail thử (`GET /api/admin/smtp/status`, `POST /api/admin/smtp/test`). Trạng thái SMTP thực tế trên `tecco1`: **`KHÔNG XÁC ĐỊNH`**.
* **Timeline API (`GET /api/documents/{doc_id}/timeline`, dòng 501–518):** Trả metadata tổng quan của `Document`, mảng `steps` (kèm từng `assignee`, `signed_at`, `remark`), và mảng `events` từ `audit_logs` chuẩn hóa bởi `audit_event_out()` (`id`, `ts`, `user_id`, `username`, `action`, `status`, `ip`, `file_id`, `cert_key_ref`, `detail`, `metadata`).

### 6.5. Danh sách API Workflow W1–W4 và Notifications

Tất cả endpoint đều yêu cầu session cookie `esign_sid` + 2FA + hoàn tất onboarding (`require_mfa`), các method ghi yêu cầu thêm header `X-CSRF-Token` và `Origin` hợp lệ.

| Method & Path | Quyền & Bảo vệ bổ sung | Request tóm tắt | Response tóm tắt |
| --- | --- | --- | --- |
| `GET /api/users/assignable` | `require_mfa` | - | Danh sách user active kèm `has_cert` |
| `POST /api/documents` | `require_mfa`, chủ `file_id` | `{file_id, title, description, assignee_ids[], mode}` | `201`, chi tiết `Document` (v0, step 1) |
| `GET /api/documents` | `require_mfa` + `_can_view_document` | Query `scope=all\|pending\|created\|participated`, `status` | Danh sách tóm tắt `Document` |
| `GET /api/documents/{doc_id}` | `require_mfa` + `_can_view_document` | Query `track=true\|false` (ghi `doc_view` audit) | Chi tiết `Document`, `steps`, `versions`, cờ `can_*` |
| `GET /api/documents/{doc_id}/timeline` | `require_mfa` + `_can_view_document` | - | `{document_id, status, steps[], events[]}` |
| `GET /api/documents/{doc_id}/file` | `require_mfa` + `_can_view_document` | - | Binary PDF hiện tại + ghi audit `download` |
| `GET /api/documents/{doc_id}/versions/{version_no}/file` | `require_mfa` + `_can_view_document` | - | Binary PDF phiên bản `vN` + audit `download` |
| `POST /api/documents/{doc_id}/verify` | `require_mfa` + view + `verify_rate` (30/60s) | Query `version_no?` | `{document_id, file_id, signatures[], all_ok}` |
| `POST /api/documents/{doc_id}/sign` | `require_mfa` + assignee pending + `sign_rate` (10/60s) + **PIN** | `{cert_id, mode, image_id?, page, box, reason?, location?, title?, show, level, pin, next_action?, next_assignee_ids?, next_mode?}` | `{job_id, version_no, step_completed, document}` |
| `POST /api/documents/{doc_id}/assign` | `require_mfa` + người ký hoàn tất bước; chặn `409` nếu gắn W6 | `{assignee_ids[], mode}` | Chi tiết `Document` đã mở bước tiếp theo |
| `POST /api/documents/{doc_id}/complete` | `require_mfa` + người ký hoàn tất bước; chặn `409` nếu gắn W6 | - | Chi tiết `Document` trạng thái `completed` |
| `POST /api/documents/{doc_id}/reject` | `require_mfa` + assignee pending + **PIN** | `{reason, pin, failure_reason_id?}` | Chi tiết `Document` trạng thái `rejected` (kèm `task_status` nếu W6) |
| `POST /api/documents/{doc_id}/cancel` | `require_mfa` + creator/admin + **PIN**; chặn `409` nếu gắn W6 | `{reason?, pin}` | Chi tiết `Document` trạng thái `cancelled` |
| `GET /api/notifications` | `require_mfa` (của user hiện tại) | Query `unread_only`, `limit` (1..200) | `{unread_count, items[]}` |
| `GET /api/notifications/unread-count` | `require_mfa` | - | `{unread_count}` |
| `POST /api/notifications/{id}/read` | `require_mfa` + chủ notification | - | `{ok, id, unread_count}` |
| `POST /api/notifications/read-all` | `require_mfa` | - | `{ok, marked, unread_count: 0}` |

---

## 7. Thiết kế và hiện thực W5–W8

Toàn bộ W5–W8 **ĐÃ CÓ CODE ĐẦY ĐỦ** trong repository (commit `eea82b4`, kèm `README_W5.md`, `README_W6.md`, `README_W7.md`, `README_W8.md` và bộ kiểm thử `test_wfengine.py`, `test_w6_signing.py`, `test_w7_wfengine_playwright.py`, `test_w8_builder_templates.py`, `test_w8_builder_playwright.py`). Trạng thái triển khai thực tế lên server `tecco1` là **`KHÔNG XÁC ĐỊNH`**.

### 7.1. Kiến trúc Engine và kiểu Node (`wf_engine.py`, `wf_hooks.py`, `wf_signing.py`)

Workflow Engine W5–W8 vận hành theo phân cấp **`Workflow -> Stage (tuần tự theo order) -> Task -> Todo`**, tách biệt với luồng ký W1–W4 nhưng tích hợp trực tiếp ở tầng giao dịch thông qua registry `StageHandler` (`on_enter`, `before_complete`, `after_complete` đăng ký tại `create_app()` qua `register_w6_handlers()`):

| Kiểu Stage (`STAGE_TYPES`) | Mô tả hành vi trong Engine | Yêu cầu chứng thư / PIN | Xử lý thất bại / từ chối |
| --- | --- | --- | --- |
| `normal` | Xử lý tác vụ thông thường; assignee hoàn thành qua `POST /api/todos/{id}/complete` (có thể nhập text `result`). | Không | `POST /api/todos/{id}/fail` (bắt buộc `failure_reason_id`) → `task.status = "failed"`. |
| `approve` (`ApproveStageHandler`) | Phê duyệt logic (không ký số PDF). `POST /api/todos/{id}/complete` nhận `decision = "approve" \| "reject"` (mặc định `"approve"`). | Không | `decision="reject"` bắt buộc `failure_reason_id` → gọi `fail_todo(..., decision="reject")` → `task.status = "failed"`. |
| `sign` (`SignStageHandler`) | Khi vào stage (`on_enter`): bắt buộc `task.document_id` đã có (`409` nếu thiếu), tạo `DocumentVersion` v0 nếu chưa có, mở `WorkflowStep` (`task_id = task.id`), gắn `todo.workflow_step_id` & `todo.step_assignee_id`. Chặn `409` mọi thao tác complete thủ công (`_signed_verified=True`). Khi ký đủ (`POST /api/tasks/{id}/sign` hoặc `/api/documents/{id}/sign`), tự ghi JSON tham chiếu vào `todo.result` và đóng todo/chuyển stage. | **Có** (Certificate + PIN 6 số + `StageMember`) | `POST /api/tasks/{id}/reject`, `/api/documents/{id}/reject`, hoặc `/api/todos/{id}/fail` đều bắt buộc PIN + `failure_reason_id` → `doc.status = "rejected"` & `task.status = "failed"`. |

### 7.2. Cấu hình, gán người xử lý và lưu trữ định nghĩa

* **Tham số & cờ cấu hình thực tế có trong DB/code:**
  * `Workflow`: `name`, `slug`, `category`, `description`, `guide_html` (sanitized allowlist), `visibility` (`followers_only` | `all_visible`), `status` (`active` | `closed`).
  * `Stage`: `order` (tuyến tính `1..N`), `name`, `type`, `sla_hours` (`1..8760`, tính `deadline = now + sla_hours`; quá hạn `is_overdue` suy diễn động khi `status == "processing"` và `deadline < now`), `guide_html`, `assign_mode` (`any` | `all`), `is_active` (W8 dùng để ẩn stage đã có lịch sử mà không xóa).
  * `FormField`: 7 kiểu (`text`, `textarea`, `date`, `file`, `number`, `select`, `user`), `required`, `placeholder`, `options`, `order`, `is_active`. Giá trị lưu dạng JSON `{ "<field_id>": value }` trong `tasks.custom_values`.
  * `WorkflowRole`: 4 vai trò (`admin`, `supervisor`, `creator`, `viewer`).
  * `WorkflowFailureReason`: danh mục lý do thất bại chuẩn hóa của từng workflow.
  * **Những cờ KHÔNG CÓ trong engine:** Không có rẽ nhánh điều kiện (conditional branching), không có quay lui/trả về bước trước (return/rollback stage), không có bỏ qua bước (skip stage), không có cờ cho phép/cấm chuyển tiếp tự do hay thêm người động giữa chừng.
* **Cách gán người xử lý (`enter_stage` trong `wf_engine.py:298-358`):**
  * Cấu hình tĩnh theo `stage_members` (gắn `user_id` trực tiếp).
  * Khi `Task` tạo mới hoặc chuyển sang stage kế tiếp, mặc định giao `Todo` cho toàn bộ thành viên active của stage; cho phép người tạo/hoàn thành truyền tập con `assignee_ids` / `next_assignee_ids` với điều kiện mọi ID phải nằm trong `stage_members`.
* **Lưu định nghĩa & Template (`wf_templates.py`, `wf_builder.py`):**
  * Định nghĩa workflow đang chạy lưu trong các bảng quan hệ (`workflows`, `stages`, `stage_members`, `form_fields`, `workflow_roles`, `workflow_failure_reasons`).
  * Bảng `templates` lưu mẫu dưới dạng JSON (`definition` đã chuẩn hóa qua `validate_template_definition()`). Hệ thống tự seed **5 mẫu nội bộ (`is_builtin=True`)** khi khởi động: `tpl-cong-van-den`, `tpl-cong-van-di`, `tpl-cham-cong`, `tpl-trinh-ky-hop-dong-ho-so`, `tpl-phe-duyet-thanh-toan`.
  * Hỗ trợ `POST /api/workflows/from-template` (trả `warnings` không chặn cứng nếu bước `sign` thiếu thành viên/cert/PIN), `clone`, `save-as-template`.
  * **Quy tắc bảo vệ cấu trúc W8 (`wf_builder.py`):** Khi còn task `processing`, chặn `409` việc đổi thứ tự stage, đổi `stage.type`, xóa/vô hiệu stage có task `processing`, chèn stage vào trước stage đang `processing`, đổi `assign_mode` khi có todo `doing`, hoặc gỡ thành viên đang có todo `doing`. Khi stage/field đã có dữ liệu lịch sử nhưng không còn task `processing`, xóa stage sẽ tự chuyển `is_active=false`; `form_field` đã có dữ liệu không cho đổi `type` hoặc xóa (`409`), chỉ cho đặt `is_active=false`.

### 7.3. Máy trạng thái và tóm tắt API W5–W8 (`routes_wfengine.py`)

```mermaid
stateDiagram-v2
    [*] --> processing : POST /api/workflows/{id}/tasks
    processing --> processing : Stage advances (normal/approve/sign)
    processing --> completed : Last stage completed
    processing --> failed : todo/fail, approve reject, sign reject, task/cancel
    completed --> [*]
    failed --> [*]
```

* **`Task.status` (`TASK_STATUSES`):** `"processing"`, `"completed"`, `"failed"` (kèm `archived_at` khi lưu trữ, chỉ archive được khi không còn `processing`).
* **`Todo.status` (`TODO_STATUSES`):** `"doing"`, `"done"`, `"failed"`, `"cancelled"` (khi `mode="any"` hoặc `task` failed/cancelled, các todo `doing` còn lại tự chuyển `"cancelled"`).
* **Các nhóm endpoint chính trong `backend/app/routes_wfengine.py`:**
  * **Templates & Builder:** `GET /api/templates`, `GET /api/templates/{id}`, `POST /api/workflows/from-template`, `POST /api/workflows`, `GET /api/workflows`, `GET /api/workflows/{id}`, `PATCH /api/workflows/{id}`, `POST /api/workflows/{id}/close|reopen|clone|save-as-template`, và các endpoint chi tiết `/stages*`, `/stages/{sid}/members*`, `/form-fields*`, `/roles*`, `/failure-reasons*`.
  * **Board, Jobs & Todos:** `GET /api/workflows/{id}/board`, `GET /api/jobs`, `GET /api/jobs/export` (CSV chống formula injection), `GET /api/todos`, `POST /api/todos/{id}/complete`, `POST /api/todos/{id}/fail`.
  * **Task & Tích hợp ký W6:** `POST /api/workflows/{id}/tasks`, `GET /api/tasks/{id}`, `GET /api/tasks/{id}/timeline`, `PATCH /api/tasks/{id}`, `POST/DELETE /api/tasks/{id}/followers*`, `POST /api/tasks/{id}/archive|restore|cancel`, `POST /api/tasks/{id}/document`, `GET /api/tasks/{id}/document/file`, `POST /api/tasks/{id}/document/verify`, `POST /api/tasks/{id}/sign`, `POST /api/tasks/{id}/reject`.

---

## 8. Frontend

* **Công nghệ & nguyên tắc bảo mật SPA:** React 18 + TypeScript + Vite (`frontend/package.json`), không dùng router ngoài, không dùng Redux/Zustand, không dùng `localStorage`/`sessionStorage`, không dùng `dangerouslySetInnerHTML`/`innerHTML` (được kiểm tra tĩnh tự động trong `backend/tests/test_e2e_playwright.py::test_frontend_static_security_checks`).
* **State management & gọi API (`frontend/src/App.tsx`, `frontend/src/lib/api.ts`, `usePolling.ts`):**
  * State tập trung ở `App.tsx` (`me`, `route`, `tab`, `sidebarWorkflows`) và local component state (`useState`, `useEffect`, `useCallback`).
  * `apiJson` / `apiBytes` dùng `fetch(..., { credentials: "same-origin" })`; cookie `esign_sid` là `HttpOnly` do trình duyệt quản lý, còn `csrfToken` giữ trong biến JS module-level của `api.ts` và tự gắn header `X-CSRF-Token` cho method ghi.
  * Cập nhật thời gian thực bằng polling có kiểm soát tab ẩn (`useVisibilityPolling` mỗi 25s cho chuông thông báo, danh sách/chi tiết task và 30s cho sidebar/workflows).
* **Routing (`frontend/src/lib/router.ts`) & Danh sách màn hình:**

| Route / Điều kiện | Component | Chức năng chính |
| --- | --- | --- |
| Gate chưa đăng nhập / chưa 2FA | `LoginView.tsx` | Đăng nhập mật khẩu, thiết lập TOTP (QR Code `qrcode`) + lưu recovery codes, xác thực TOTP/recovery code. |
| Gate `me.onboarding_required` | `OnboardingWizard.tsx` | Wizard 4 bước bắt buộc lần đầu (hoặc bước 2 nếu đổi phiên bản điều khoản): (1) Hồ sơ + quản lý trực tiếp, (2) Cuộn đọc điều khoản + OTP, (3) Upload & tách nền/xoay ảnh chữ ký, (4) Đặt PIN ký 6 số & tự cấp chứng thư. |
| `/` (tab `sign`) | `SignWorkspace.tsx` | Ký lẻ PDF/Office: upload, chọn chứng thư, chế độ `text`/`image`/`both`, preset, kéo thả tọa độ (`PdfPreviewBox`), nhập PIN (`PinModal`). |
| `/` (tab `workflow`) hoặc `/documents/:uuid` | `WorkflowView.tsx` | Giao diện W4: danh sách luồng ký (`pending`, `created`, `participated`, `all`), tạo luồng ký, ký/chuyển tiếp/hoàn tất/từ chối/hủy (PIN), `WorkflowTimeline`. |
| `/` (tab `docs`) | `DocumentsView.tsx` | Quản lý file upload/signed cá nhân (xem, mở ký, xác minh, xóa). |
| `/` (tab `verify`) | `VerifyView.tsx` | Upload hoặc chọn file để xác minh chữ ký số, trạng thái thu hồi CRL và TSA. |
| `/` (tab `account`) | `AccountSettingsView.tsx` | Xem hồ sơ cá nhân, đặt/đổi PIN ký 6 số (kèm TOTP/recovery), đổi mật khẩu. |
| `/` (tab `admin`, `me.role="admin"`) | `AdminView.tsx` | Quản trị user (tạo + cấp cert tự động, vô hiệu hóa/kích hoạt, mở khóa đăng nhập/PIN, reset 2FA/PIN/onboarding, xóa user an toàn `409`), quản lý cert (`revoke`/`deactivate`), panel kiểm tra SMTP & test mail, cảnh báo hết hạn PKI, xem `audit_logs` chỉ đọc. |
| `/jobs` | `wf/JobsView.tsx` | Danh sách nhiệm vụ W7 theo tab vai trò, pill trạng thái, `FilterDrawer`, đồng bộ URL query, xuất CSV. |
| `/todos` | `wf/TodosView.tsx` | Bảng việc cần làm của tôi, lọc trạng thái/vai trò, giải mã JSON `todo.result`. |
| `/workflows` | `wf/WorkflowsListView.tsx` | Danh sách quy trình nhóm theo category, `ProgressBar` thống kê, nút **+ Tạo quy trình** & `TemplateGalleryModal`. |
| `/workflows/new`, `/workflows/:id/edit` | `wf/WorkflowBuilderView.tsx` | Builder W8: thông tin chung, `RichTextEditor` + `<SafeHtml />`, `StageBuilder`, `FormFieldBuilder`, phân quyền vai trò, lý do thất bại, cảnh báo cert/PIN. |
| `/workflows/:id/people` | `wf/WorkflowPeopleView.tsx` | Quản lý `workflow_roles` và `stage_members` (chế độ chỉ đọc cho `supervisor`). |
| `/workflows/:id`, `/workflows/:id/archive` | `wf/WorkflowBoardView.tsx` | Bảng Kanban theo stage + 2 cột `completed`/`failed` (không kéo-thả), tab danh sách, `CreateTaskModal`, menu `⋯` (sửa/nhân bản/lưu mẫu/đóng/mở lại/archive). |
| `/tasks/:id` | `wf/TaskDetailView.tsx` | Chi tiết task, đếm ngược SLA, `custom_values`, tab *Tài liệu & Ký* (`TaskSignPanel` tái sử dụng `PdfPreviewBox` & `PinModal`), tab *Lịch sử* (`ActivityTimeline`), thao tác theo `normal`/`approve`/`sign`. |

* **Tính năng giao diện nổi bật:** `NotificationBell.tsx` hiển thị badge chưa đọc tiếng Việt và điều hướng thẳng tới `/tasks/{task_id}` hoặc `/documents/{doc_id}`; `PdfPreviewBox.tsx` dùng `pdfjs-dist` worker cục bộ (`pdf.worker.min.mjs`) kết hợp `coords.ts` (`convertToPdfPoint`/`convertToViewportPoint`) xử lý chính xác trang xoay `0/90/180/270°` và `CropBox/MediaBox` lệch gốc; `SafeHtml.tsx` parse HTML bằng `DOMParser` qua allowlist thẻ/URL.

---

## 9. Bảo mật

| Lớp bảo mật | Cơ chế cài đặt trong code | Bằng chứng |
| --- | --- | --- |
| **Xác thực & Mật khẩu** | Băm `Argon2id` (`argon2.PasswordHasher()`), chống dò timing bằng `DUMMY_HASH`, mật khẩu tối thiểu 10 ký tự gồm chữ hoa/thường/số, khóa tài khoản 15 phút sau 5 lần đăng nhập hoặc xác thực 2FA sai. | `backend/app/security.py`, `backend/app/routes_auth.py` |
| **2FA TOTP bắt buộc** | Mọi user phải qua TOTP (`pyotp`, mã hóa secret trong DB bằng Fernet `TOTP_ENC_KEY`) hoặc 10 mã khôi phục dùng 1 lần (HMAC-SHA256); chống replay bằng `totp_last_step`. | `backend/app/security.py`, `backend/app/routes_auth.py` |
| **PIN ký 6 chữ số** | Băm `Argon2id`; từ chối PIN yếu (lặp, liên tiếp, đối xứng, danh sách phổ biến, trùng mật khẩu); đặt/đổi PIN bắt buộc xác nhận 2FA; khóa chức năng ký 15 phút (HTTP `423`, `X-Pin-Error: pin_locked`) nếu sai 5 lần trong cửa sổ 10 phút; tuần tự hóa per-user bằng `_pin_lock` + `FOR UPDATE`. | `backend/app/pin.py`, `backend/app/security.py`, `backend/app/routes_auth.py` |
| **Quản lý phiên & CSRF** | Cookie `esign_sid` (`HttpOnly`, `SameSite=Strict`, `Secure` cấu hình theo `COOKIE_SECURE`, TTL 480 phút), DB chỉ lưu `sha256(token)`, xoay phiên (session rotation) sau 2FA, xóa mọi phiên khác khi đổi mật khẩu hoặc vô hiệu hóa user. Mọi method ghi phải khớp header `Origin == Host` (hoặc `X-Forwarded-Host`) và `X-CSRF-Token` so sánh `hmac.compare_digest`. | `backend/app/deps.py`, `backend/app/main.py`, `backend/app/routes_auth.py` |
| **Phân quyền & Cách ly hạ tầng** | Chống IDOR bằng `404` cho tài nguyên không có quyền (`get_file`, `_get_doc_for_view`, `get_visible_task`). Container chạy non-root UID riêng, `read_only`, `cap_drop: [ALL]`, `no-new-privileges:true`, không mount `docker.sock` hay `root.key`. `api` giao tiếp `signer`/`ca` qua mạng `internal: true` kèm `X-Signer-Token`/`X-CA-Token` (`hmac.compare_digest`). | `docker-compose.yml`, `backend/tests/test_architecture.py`, `signer/service.py`, `ca/service.py` |
| **Rate limit & Proxy** | `RateLimiter` cửa sổ trượt in-memory (`login: 10/60s` theo IP & username, `sign: 10/60s`, `upload: 20/60s`, `verify: 30/60s`, `smtp_test: 5/60s`, `onb-*: 10/60s`). Chỉ đọc `X-Forwarded-For` khi `TRUST_PROXY=true` và peer khớp `TRUSTED_PROXIES=caddy`. | `backend/app/security.py`, `backend/app/deps.py`, `backend/app/config.py` |
| **Kiểm soát nội dung & XSS/CSP** | Nginx đặt CSP strict (`default-src 'self'; object-src 'none'; frame-ancestors 'none'`). Backend từ chối PDF có `/JavaScript`, `/JS`, `/Launch`, `/RichMedia`, `/EmbeddedFile` hoặc mã hóa; từ chối file Office chứa XXE, Zip Slip, Zip Bomb, OLE/ActiveX, VBA macro, external relationship. HTML rich-text lọc allowlist ở cả backend (`html_sanitize.py`) lẫn frontend (`SafeHtml.tsx`). CSV export escape tiền tố công thức `= + - @ \t \r`. | `frontend/nginx.conf`, `backend/app/services.py`, `converter/worker.py`, `backend/app/html_sanitize.py`, `frontend/src/components/wf/SafeHtml.tsx` |
| **Log & Audit** | Tắt `/docs`, `/redoc`, `/openapi.json`. `signer`, `ca`, `converter` không ghi log request tránh lộ token/passphrase/dữ liệu. Mọi sự kiện chính ghi vào `audit_logs` append-only. | `backend/app/main.py`, `backend/app/audit.py`, `signer/service.py`, `ca/service.py` |
| **Lưu ý ngoại lệ PIN trên Task Cancel** | `POST /api/documents/{id}/cancel` (W1–W4) yêu cầu PIN ký 6 số, nhưng `POST /api/tasks/{id}/cancel` (W6) hủy luôn bước ký/tài liệu gắn kèm mà **không** kiểm tra PIN ký. | `backend/app/routes_workflow.py:1041` vs `backend/app/routes_wfengine.py:1518-1534` |

---

## 10. Khoảng trống và rủi ro

1. **Lỗi runtime ở endpoint thêm lý do thất bại W8 (`routes_wfengine.py:1056`):** Hàm `post_failure_reason` khai báo type hint `body: ReasonCreateIn`, nhưng schema thực tế định nghĩa ở dòng 157 là `ReasonIn` (`ReasonCreateIn` không tồn tại trong file). Với FastAPI/Python runtime, đăng ký hoặc gọi endpoint `POST /api/workflows/{id}/failure-reasons` sẽ gặp `NameError` nếu chưa sửa tên schema (và hiện chưa có test case nào gọi trực tiếp endpoint này).
2. **Không thể scale ngang đa worker (`--workers 1`):** `RateLimiter`, `_DOC_LOCKS`, `_TASK_LOCKS`, `_PIN_LOCKS` đều lưu in-memory trong một process `uvicorn` (`backend/Dockerfile:20-21`, `security.py:134`). Ngoài ra, `sign_document()` giữ cả lock bộ nhớ lẫn row lock PostgreSQL `SELECT ... FOR UPDATE` trong suốt thời gian chờ HTTP sang `signer` (timeout tối đa 120s), có nguy cơ nghẽn kết nối DB nếu `signer` hoặc `tsa` chậm.
3. **Passphrase `.p12` dùng chung toàn hệ thống:** Tất cả file `.p12` người dùng đều mã hóa bằng một giá trị duy nhất `secrets/p12_passphrase` (`ca/service.py`, `signer/service.py`). Nếu lộ `p12_passphrase` và truy cập được thư mục `issued/`, toàn bộ khóa ký bị ảnh hưởng.
4. **Dịch vụ `converter` không có auth token nội bộ:** Khác với `signer` (`X-Signer-Token`) và `ca` (`X-CA-Token`), `converter/server.py` không kiểm tra secret header — bảo vệ hoàn toàn dựa vào mạng Docker `internal: true`.
5. **Quản lý schema thủ công thay vì Alembic:** `migrate_db()` (`backend/app/models.py:479-565`) tự viết `ALTER TABLE` cho DB cũ nên thiếu một số ràng buộc FK (như `users.manager_user_id`, `users.signature_image_file_id`) và bảng `users` chưa có `UNIQUE` index cho `email` ở tầng DB (chỉ kiểm tra trùng trong code Python).
6. **Giới hạn của bảo vệ Audit & Terms:** Trigger `audit_logs` chỉ chặn `UPDATE`/`DELETE` (chưa có trigger `BEFORE TRUNCATE` ở PostgreSQL); bảng bằng chứng pháp lý `terms_acceptances` chưa có DB trigger append-only.
7. **Tổ chức nhân sự sơ khai:** Không có bảng phòng ban/nhóm; `users.department` là chuỗi tự do phân biệt hoa/thường khi lọc `role=team`; `users.manager_user_id` chưa được tham gia vào bất kỳ logic phân công hay phê duyệt nào.
8. **Thiếu deep-link cho Task W5–W8 trong Email:** `backend/app/notifications.py::document_link` chỉ sinh URL `/documents/{document_id}`. Các task W5–W8 chưa gắn `document_id` (hoặc ở các bước `normal`/`approve` trước bước `sign`) khi gửi email sẽ không kèm liên kết mở thẳng `/tasks/{task_id}`.
9. **Rủi ro thiếu file khi chạy script backup mặc định:** `deploy/scripts/backup.sh` chỉ backup `pg_dump`, `pki-data` và config; volume `esign_api-data` (chứa `/data/files`) không tự động được sao lưu nếu người vận hành quên chạy lệnh `tar` bổ sung hoặc quên truyền `DATA_DIR_SRC` (`README_DEPLOY.md:317-327`).
10. **Rác/build artifact trong Git & lỗi nhỏ trong compose test:** Repo đang track `frontend/node_modules/`, `frontend/dist/`, `backend/**/__pycache__/*.pyc`, `tsconfig.tsbuildinfo`; `docker-compose.test.yml:265,270` khai báo lặp `ca: {condition: service_healthy}` trong `depends_on` của service `tests`.
11. **Điều khoản sử dụng vẫn là bản nháp:** `backend/app/terms_agreement.md` ghi `version: 1.0-draft` kèm dòng cảnh báo chờ bộ phận pháp chế rà soát.
12. **Khóa `tsa.key` không mã hóa & phụ thuộc vận hành thủ công:** `tsa.key` không đặt passphrase để chạy tự động; việc gia hạn `root.crl` mỗi năm bằng `root.key` offline và cấu hình cron `renew_crl.sh` hoàn toàn thủ công; chưa có alerting ra ngoài khi cert/CRL sắp hết hạn ngoài log warning.
13. **Điểm nghẽn hiệu năng truy vấn:** `list_documents` (`routes_workflow.py:482`) gọi `_document_summary()` lặp trên từng document (N+1 queries); `WorkflowsListView.tsx` gọi song song `GET /api/workflows/{id}/board?per_column=1` cho mọi workflow (`wfApi.ts:499`); `JobsView.tsx:131-138` lọc `creator_id`/`assignee_id` phía client trên từng trang 20 bản ghi.

---

## 11. PHỤ LỤC – Khả năng đáp ứng quy trình "Đơn xin nghỉ phép"

| # | Yêu cầu quy trình "Đơn xin nghỉ phép" | Đáp ứng | Giải thích & Bằng chứng mã nguồn |
| --- | --- | --- | --- |
| **a** | Tạo được tài liệu PDF từ dữ liệu form online (có bộ sinh PDF/template chưa, có hỗ trợ font tiếng Việt không)? | **KHÔNG** | Không có thư viện/engine sinh PDF từ dữ liệu form hay HTML/DOCX template (không có `weasyprint`, `reportlab`, `fpdf`, `jinja2`). Hệ thống chỉ nhận file `.docx/.doc/.xlsx/.pptx` đã dựng sẵn để `converter` (LibreOffice + `NotoSans-Regular.ttf`, `fonts-noto-core`) chuyển sang PDF (`converter/worker.py`, `backend/app/services.py::convert_office`). |
| **b** | Một PDF có thể nhận 3 chữ ký nối tiếp từ 3 người khác nhau mà chữ ký trước vẫn hợp lệ không? | **CÓ** | `signer/esign_core.py::sign_pdf` dùng `IncrementalPdfFileWriter`, không đặt `DocMDP`, tự tăng tên field `Signature1..N`. Đã test thành công 4 chữ ký nối tiếp + xác minh tất cả chữ ký đều hợp lệ qua `pyHanko` và `pdfsig` (`backend/tests/test_workflow_signing.py::test_w2_e2e_4_signers_real_pyhanko_and_concurrency`). |
| **c** | Có thể định nghĩa trước người/nhóm ký ở từng bước và khóa cứng thứ tự không? | **MỘT PHẦN** | Trong W5–W8, có thể định nghĩa trước danh sách **cá nhân cụ thể** ở từng bước qua `stage_members` và khóa cứng thứ tự tuyến tính `stages.order` (`backend/app/models.py`, `wf_builder.py`); nhưng **không** định nghĩa được theo "nhóm" hay "phòng ban". Trong W1–W4 chỉ giao bước tiếp theo ad-hoc lúc thực thi. |
| **d** | Có cờ cho phép/không cho phép: chuyển tiếp, chuyển lùi (trả về bước trước), bỏ qua bước, thêm người xử lý không? | **KHÔNG** | Bảng `stages` và `workflow_steps` không có bất kỳ cờ cấu hình nào cho phép/cấm chuyển tiếp tự do, trả về bước trước (rollback), bỏ qua bước (skip) hay thêm người xử lý vào bước/task đang chạy (`backend/app/models.py:185-199, 280-292`, `backend/app/wf_engine.py`). |
| **e** | Có phân biệt "ký nháy" với "ký phê duyệt" và có lý do/ý kiến đi kèm chữ ký không? | **MỘT PHẦN** | **Có** lý do/ý kiến đi kèm chữ ký (`reason` ghi vào `/Reason` trong PDF, `step_assignees.remark`, `document_versions.note`, `todo.result`). Tuy nhiên **không** phân biệt hai kiểu chữ ký số "ký nháy" và "ký phê duyệt" (hệ thống chỉ tách bước duyệt logic `approve` không dùng chứng thư với bước ký số `sign`). |
| **f** | Có thao tác "Từ chối" kèm lý do bắt buộc không; kết thúc ở trạng thái nào? | **CÓ** | W1–W4 (`POST /api/documents/{id}/reject`) bắt buộc `reason` + PIN → kết thúc ở `documents.status = "rejected"`, `workflow_steps.status = "rejected"`. W5–W6: ở bước `sign` bắt buộc `failure_reason_id` + `reason` + PIN → `documents.status = "rejected"` & `tasks.status = "failed"`; ở bước `approve` (`decision="reject"`) hoặc bước `normal` (`POST /api/todos/{id}/fail`) bắt buộc `failure_reason_id` → kết thúc ở `tasks.status = "failed"` (`routes_workflow.py:927-1030`, `wf_engine.py:458-463, 508-549`). |
| **g** | Có cơ chế tạo phiên bản tài liệu mới khi bị trả lại và đánh dấu bản cũ không? | **KHÔNG** | `document_versions` chỉ sinh phiên bản mới sau mỗi lần ký (`routes_workflow.py:748-751`). Không có luồng trả lại để sửa và upload bản mới đánh dấu thay thế bản cũ; thậm chí W6 chặn `409` việc đổi tài liệu gắn task sau khi bước `sign` đã bắt đầu (`backend/app/wf_signing.py::has_sign_stage_started`, `routes_wfengine.py:1287-1288`). |
| **h** | Có API/callback để hệ thống ngoài (Online Form) tạo workflow và đọc trạng thái theo mã tham chiếu không? | **KHÔNG** | Không có xác thực machine-to-machine (API key/OAuth2/HMAC), mọi API đều bắt buộc `require_mfa` (cookie phiên người dùng + 2FA TOTP + Onboarding). Bảng `tasks`/`documents` không có cột mã tham chiếu ngoài (`external_ref`) và không có cơ chế webhook/callback gửi ra ngoài. |
| **i** | Có ủy quyền/người thay thế khi người xử lý vắng không? | **KHÔNG** | Không có bảng hay cơ chế ủy quyền (`delegation`) hoặc người thay thế tạm thời (`substitute`). Cách xử lý gián tiếp duy nhất hiện tại là gán nhiều `user_id` vào `stage_members` với `assign_mode = "any"`. |
| **j** | Có xuất/tải PDF cuối cùng kèm lịch sử xử lý không? | **MỘT PHẦN** | Tải được file PDF cuối cùng đã nhúng đầy đủ chữ ký số, `/Reason` và timestamp (`GET /api/documents/{id}/file`, `GET /api/tasks/{id}/document/file`), và đọc được lịch sử JSON qua Timeline API (`/api/documents/{id}/timeline`, `/api/tasks/{id}/timeline`); nhưng **không** có tính năng xuất file PDF đính kèm trang tổng hợp lịch sử xử lý/audit log (Certificate of Completion). |
| **k** | Có dữ liệu phòng ban và quản lý trực tiếp để tự xác định người phê duyệt không? | **MỘT PHẦN** | Bảng `users` **có** cột `department` (text tự do), `manager_name` (text tự do) và `manager_user_id` (self-FK `users.id`), nhưng không có bảng danh mục phòng ban/chức danh và `wf_engine.py` **chưa** sử dụng các cột này để tự động gán người phê duyệt (`stage_members` hoàn toàn gán tĩnh). |

---

## 12. Tổng hợp các mục "KHÔNG XÁC ĐỊNH"

| Hạng mục chưa xác định | Lý do không xác định được từ repo cục bộ | Cần kiểm tra/bổ sung trên server `tecco1` (`/opt/esign-app/esign`) |
| --- | --- | --- |
| **1. Phiên bản & trạng thái deploy thực tế trên `tecco1`** | Repo cục bộ đã có code đầy đủ tới W8 (`eea82b4`) kèm bản sửa cục bộ `README_DEPLOY.md`, nhưng không có quyền SSH để kiểm tra commit đang chạy và container đang bật trên `tecco1`. | Chạy `git rev-parse HEAD` và `docker compose ps` tại `/opt/esign-app/esign` trên `tecco1` để xác nhận đã deploy W5–W8 hay vẫn đang chạy W4 (hoặc W1–W4 + CA/PIN/Onboarding). |
| **2. Cấu hình `.env` và `secrets/` thực tế** | `.env` và thư mục `secrets/` bị loại khỏi Git; chỉ thấy mẫu `.env.example` và danh sách biến trong `docker-compose.yml`. | Kiểm tra trên `tecco1` (không in bí mật): đã bật `SMTP_HOST`/`APP_BASE_URL` chưa, giá trị `WORKFLOW_RETENTION_DAYS`, `COOKIE_SECURE`, `ORG`, `CRL_BASE`, `HTTP_PORT`/`HTTPS_PORT`. |
| **3. Trạng thái vận hành PKI & Backup thực tế** | Các thao tác vận hành thực hiện ngoài Git. | Xác minh `root.key` đã xóa khỏi server và lưu offline chưa; cron `deploy/scripts/renew_crl.sh` đã cấu hình chưa; lịch backup volume `esign_api-data` + `backup.sh`; máy trạm nội bộ đã cài `public/root.crt` chưa. |
| **4. CI/CD và hệ thống giám sát ngoài repo** | Không có file workflow CI/CD hay cấu hình monitoring/alerting trong repo. | Xác nhận quy trình build/deploy (thủ công hay có runner ngoài) và công cụ giám sát log/container/dung lượng đĩa trên `tecco1`. |
| **5. Tài liệu đặc tả nghiệp vụ gốc trước W5** | Repo chỉ có `README.md`, `README_DEPLOY.md` và `README_W5.md`..`README_W8.md`; không có tài liệu PRD/SRS cho M4–M6 và W1–W4 ngoài code và test. | Bổ sung tài liệu yêu cầu gốc (nếu có) để đối chiếu độ phủ nghiệp vụ ngoài code. |
