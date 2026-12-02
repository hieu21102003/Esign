# Hướng dẫn triển khai & vận hành `esign` (Ubuntu + Docker Compose, W1–W8)

Tài liệu này hướng dẫn đầy đủ quy trình **cài mới (fresh deploy)**, **thiết lập lần đầu**, **nâng cấp lên W5–W8 không mất dữ liệu**, **cấu hình domain/HTTPS/SMTP**, và **sao lưu – khôi phục – xử lý sự cố** trên server Ubuntu.

---

## 0. Kiến trúc & yêu cầu hệ thống

### 8 service trong `docker-compose.yml`

| Service | Vai trò | Mạng | Ghi chú bảo mật |
| --- | --- | --- | --- |
| `caddy` | Reverse proxy duy nhất ra ngoài (`80` → `443` HTTPS, `/pki/*` phục vụ CRL HTTP) | `edge` | Cổng duy nhất mở ra host |
| `web` | Frontend React/Vite (`nginx:1.27-alpine`, nội bộ port `8080`) | `edge` | `read_only`, CSP strict `'self'` |
| `api` | Backend FastAPI W1–W8 (UID `10004`, `--workers 1`, nội bộ port `8000`) | `internal`, `edge` | Không đọc được `.p12` / khóa CA |
| `db` | PostgreSQL 16 (`pg-data`, UID `70`) | `internal` | Không mở port ra host |
| `signer` | Ký số PDF pyHanko + TSA + xác minh CRL (UID `10002`) | `internal` | Đọc `:ro` `issued/` & `public/` |
| `ca` | Intermediate CA nội bộ cấp/thu hồi `.p12` khi tạo user (UID `10005`) | `internal` | Chỉ dùng Intermediate, không có `root.key` |
| `converter` | LibreOffice headless đổi Word/Office sang PDF (UID `10001`) | `internal` | Không Internet (`internal: true`) |
| `tsa` | Timestamp Authority RFC 3161 (UID `10003`) | `internal` | Ký dấu thời gian cục bộ |

### Yêu cầu tối thiểu trên server

- **OS:** Ubuntu 22.04 / 24.04 LTS (x86_64 hoặc arm64).
- **Tài nguyên:** Tối thiểu `2 vCPU`, `4 GB RAM` (LibreOffice `converter` + build frontend Node 24 cần RAM lúc build ảnh), trống tối thiểu `15 GB` ổ đĩa.
- **Nguyên tắc bắt buộc:**
  - `root.key` chỉ sinh 1 lần khi `init`, chép ra USB/kho offline và **`shred` khỏi server**.
  - Mọi mật khẩu/token đặt trong `./secrets/` (tách khỏi DB và bản backup).

---

## 1. Chuẩn bị server & tường lửa (UFW)

```bash
sudo apt update && sudo apt install -y docker.io docker-compose-plugin openssl gnupg acl ufw git
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
# Đăng xuất và đăng nhập lại (hoặc chạy `newgrp docker`) để nhận quyền docker

# Giới hạn tường lửa: chỉ cho phép SSH, HTTPS (443) và HTTP (80) từ dải LAN / VPN nội bộ
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow from 192.168.1.0/24 to any port 22 proto tcp
sudo ufw allow from 192.168.1.0/24 to any port 443 proto tcp
# Cổng 80 dùng phục vụ CRL (/pki/*.crl qua HTTP cho Adobe/Foxit) và redirect 308 -> HTTPS
sudo ufw allow from 192.168.1.0/24 to any port 80 proto tcp
sudo ufw enable
sudo ufw status verbose
```

Đưa mã nguồn vào thư mục chuẩn (ví dụ `/opt/esign`):

```bash
sudo mkdir -p /opt/esign && sudo chown -R "$USER":"$USER" /opt/esign
git clone <URL_REPO> /opt/esign
cd /opt/esign
```

---

## 2. Khởi tạo PKI & cấp chứng thư

> Nếu dùng lại PKI đã tạo sẵn ở hệ thống cũ, bỏ qua `./pki/ca.sh init` và chép thư mục `pki-data/` (không có `root.key`) vào `/opt/esign/pki-data`, rồi kiểm tra lại phân quyền UID bên dưới.

```bash
cd /opt/esign
mkdir -p pki-data secrets

# Đặt biến tạm trong shell hiện tại (KHÔNG lưu plaintext ra đĩa)
export PKI_DIR=/opt/esign/pki-data
export ORG="Tecco1"
# Thay 192.168.1.66 bằng IP hoặc hostname truy cập được từ máy trạm (CRL dùng http:// để Adobe/Foxit tải không lỗi TLS)
export CRL_BASE="http://192.168.1.66/pki"
read -r -s -p "ROOT_PASS: " ROOT_PASS; echo; export ROOT_PASS
read -r -s -p "INT_PASS:  " INT_PASS;  echo; export INT_PASS

./pki/ca.sh init
```

**Đưa `root.key` ra khỏi server (bắt buộc):**

```bash
# Chép /opt/esign/pki-data/root/private/root.key ra USB / kho offline trước khi chạy shred!
ls -lh /opt/esign/pki-data/root/private/root.key
shred -u /opt/esign/pki-data/root/private/root.key
unset ROOT_PASS
```

> `root.crl` có hạn **365 ngày**. Mỗi năm 1 lần, tạm nạp lại `root.key` trên máy offline để gia hạn `root.crl`. Vận hành thường ngày (`issue`, `revoke`, `crl-int`) chỉ dùng Intermediate CA.

**Cấp chứng thư HTTPS cho Caddy (profile `v3_server`):**

```bash
# Liệt kê đầy đủ domain và IP nội bộ để trình duyệt không báo lỗi SAN
./pki/ca.sh server server esign.internal 192.168.1.66

# Caddy dùng cap_drop: [ALL] -> server.key cần root:root quyền 600
sudo chown root:root /opt/esign/pki-data/server/server.key
sudo chmod 600 /opt/esign/pki-data/server/server.key
```

**Cấp chứng thư `.p12` ban đầu (tùy chọn; từ W4 admin cũng có thể tạo user + tự cấp chứng thư trên giao diện Quản trị):**

```bash
read -r -s -p "USER_PASS (.p12 passphrase): " USER_PASS; echo; export USER_PASS
./pki/ca.sh issue alice "Nguyễn Văn A" 365
./pki/ca.sh issue bob   "Trần Thị B" 365
```

**Phân quyền chặt theo UID từng container non-root:**

```bash
sudo chown -R 10005:10005 /opt/esign/pki-data/int
sudo chown -R 10005:10002 /opt/esign/pki-data/issued /opt/esign/pki-data/public
sudo chmod 750 /opt/esign/pki-data/issued
[ -n "$(ls -A /opt/esign/pki-data/issued/*.p12 2>/dev/null)" ] && sudo chmod 640 /opt/esign/pki-data/issued/*.p12
sudo chown -R 10003:10003 /opt/esign/pki-data/tsa
sudo chmod 600 /opt/esign/pki-data/tsa/tsa.key
```

> Cài `/opt/esign/pki-data/public/root.crt` vào **Trusted Root Certification Authorities** trên máy người dùng (Windows/macOS/Linux + Adobe Acrobat/Foxit) để tin cậy đồng thời HTTPS nội bộ và chữ ký số PAdES.

---

## 3. Khởi tạo `secrets/` và file cấu hình `.env`

Tất cả 8 file secret khai báo trong `docker-compose.yml` phải tồn tại (dù để trống `smtp_pass` nếu chưa dùng email) và chỉ cấp quyền đọc tối thiểu theo từng UID container:

```bash
cd /opt/esign
umask 077

python3 -c "import secrets; print(secrets.token_urlsafe(48), end='')" > secrets/signer_token
python3 -c "import secrets; print(secrets.token_urlsafe(48), end='')" > secrets/ca_token
# Sinh Fernet key 32-byte URL-safe base64 bằng thư viện chuẩn Python (không cần cài thêm package trên host)
python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode(), end='')" > secrets/totp_enc_key
python3 -c "import secrets; print(secrets.token_urlsafe(24), end='')" > secrets/db_password

# Nếu chưa chạy bước USER_PASS ở mục 2, tự nhập passphrase dùng chung cho mọi file .p12 mới tạo từ CA
[ -z "${USER_PASS:-}" ] && { read -r -s -p "USER_PASS (.p12 passphrase): " USER_PASS; echo; }
printf '%s' "$USER_PASS" > secrets/p12_passphrase
printf '%s' "$INT_PASS"  > secrets/int_passphrase
unset USER_PASS INT_PASS

# Mật khẩu admin khởi tạo: tối thiểu 10 ký tự, có chữ hoa, chữ thường và chữ số
read -r -s -p "ADMIN_PASSWORD: " APW; echo
printf '%s' "$APW" > secrets/admin_password
unset APW

# Mật khẩu SMTP (bấm Enter để rỗng nếu chưa cấu hình gửi mail)
read -r -s -p "SMTP_PASS (tùy chọn): " SPW; echo
printf '%s' "$SPW" > secrets/smtp_pass
unset SPW

chmod 700 secrets
chmod 400 secrets/*
umask 022  # khôi phục umask mặc định trước khi chạy git/docker về sau

# Phân quyền đọc chính xác cho ca=10005, signer=10002, api=10004, postgres=70
sudo chown 10005:10005 secrets/int_passphrase
sudo chown 10004:10004 secrets/totp_enc_key secrets/admin_password secrets/smtp_pass
sudo chown root:root   secrets/signer_token secrets/ca_token secrets/p12_passphrase secrets/db_password
sudo setfacl -m u:10002:r,u:10005:r secrets/p12_passphrase
sudo setfacl -m u:10002:r,u:10004:r secrets/signer_token
sudo setfacl -m u:10005:r,u:10004:r secrets/ca_token
sudo setfacl -m u:70:r,u:10004:r    secrets/db_password
```

Tạo `.env` từ [.env.example](.env.example):

```bash
cp .env.example .env
nano .env
```

Các biến quan trọng trong `.env`:

```dotenv
ADMIN_USERNAME=admin
PKI_HOST_DIR=./pki-data
SECRETS_DIR=./secrets
COOKIE_SECURE=true
ORG=Tecco1
CRL_BASE=http://192.168.1.66/pki

# Khóa Caddy chỉ lắng nghe trên IP LAN/VPN thật (Docker bỏ qua UFW nếu bind 0.0.0.0)
HTTP_PORT=192.168.1.66:80
HTTPS_PORT=192.168.1.66:443

# Giữ file quy trình/luồng ký vĩnh viễn (0 = không tự xóa; >0 = dọn sau N ngày kết thúc)
WORKFLOW_RETENTION_DAYS=0

# Đường dẫn web dùng tạo liên kết mở tài liệu/công việc trong email thông báo
APP_BASE_URL=https://192.168.1.66

# Cấu hình SMTP (tùy chọn; mật khẩu đọc từ secrets/smtp_pass)
# SMTP_HOST=gir05.nhanhoa.com
# SMTP_PORT=587
# SMTP_USER=info@smart-rail.vn
# SMTP_FROM=info@smart-rail.vn
# SMTP_TLS=true
```

---

## 4. Khởi chạy hệ thống & xác minh sức khỏe

```bash
cd /opt/esign
docker compose up -d --build
docker compose ps
```

Tất cả 8 container (`db`, `converter`, `tsa`, `signer`, `ca`, `api`, `web`, `caddy`) phải ở trạng thái `healthy`:

```bash
# Kiểm tra API sau lớp Caddy (tự chấp nhận cert nội bộ hoặc truyền --cacert pki-data/public/root.crt)
curl --cacert /opt/esign/pki-data/public/root.crt -sS https://192.168.1.66/api/health
# Kỳ vọng: {"status":"ok", ...}

# Xem log khởi động backend (kiểm tra DB migration & seed 5 template W8)
docker compose logs --tail=50 api
```

**Lưu ý khi `api` khởi động (`backend/app/main.py` → `create_app()`):**

- Tự động chạy `init_db()` và `migrate_db()` idempotent cho toàn bộ bảng W1–W8 (`documents`, `workflows`, `stages`, `form_fields`, `tasks`, `todos`, `templates`, cột `is_active`, trigger `audit_logs` append-only trên PostgreSQL).
- Tự động tạo tài khoản admin đầu tiên (`ADMIN_USERNAME` + `secrets/admin_password`) nếu bảng `users` đang trống.
- Tự động seed **5 mẫu quy trình nội bộ W8** (`tpl-cong-van-den`, `tpl-cong-van-di`, `tpl-cham-cong`, `tpl-trinh-ky-hop-dong-ho-so`, `tpl-phe-duyet-thanh-toan`) một cách idempotent.

---

## 5. Thiết lập lần đầu trên giao diện (W1–W8)

1. Truy cập `https://<IP_HOẶC_DOMAIN>` bằng trình duyệt đã cài `root.crt`.
2. Đăng nhập tài khoản `admin` bằng mật khẩu đã đặt ở `secrets/admin_password`, quét mã QR để bật **TOTP 2FA** (lưu **recovery codes** ở nơi an toàn).
3. Hoàn tất **Onboarding 4 bước** bắt buộc:
   - Bước 1: Họ tên hiển thị, chức danh, phòng ban, email.
   - Bước 2: Đọc & đồng ý điều khoản + xác thực OTP TOTP.
   - Bước 3: Tải ảnh chữ ký tay (hỗ trợ tách nền trắng).
   - Bước 4: Thiết lập **PIN ký số 6 chữ số** (tránh dãy dễ đoán như `123456`, `000000`, `111111`).
4. Vào tab **Quản trị**:
   - Tạo tài khoản nhân viên; hệ thống tự động gọi service `ca` cấp chứng thư `.p12` riêng nếu bật cấp chứng thư.
   - Nếu có dùng email: kiểm tra nút **Gửi email thử** để xác minh SMTP TLS.
5. Vào nhóm **Quy trình → Quản lý quy trình** (`/workflows`):
   - Chọn **Thư viện mẫu** để xem trước và khởi tạo nhanh từ 5 mẫu có sẵn, gán thành viên thực hiện cho từng bước (đặc biệt bước `sign`), hoặc chọn **+ Tạo quy trình** (`/workflows/new`) để tự thiết kế trên Workflow Builder.

---

## 6. Nâng cấp lên phiên bản mới (Upgrade lên W5–W8) không mất dữ liệu

> **TUYỆT ĐỐI KHÔNG** chạy `docker compose down -v` vì cờ `-v` sẽ xóa sạch các named volume (`pg-data` chứa database và `api-data` chứa file PDF/Word/chữ ký).

```bash
cd /opt/esign

# 1. Sao lưu trước khi nâng cấp (xem mục 8 để backup cả volume api-data)
BACKUP_PASSPHRASE_FILE=/root/backup-pass.txt ./deploy/scripts/backup.sh /var/backups/esign

# 2. Kéo mã nguồn mới
git pull --ff-only

# 3. Kiểm tra lại .env và secrets (nếu bản cũ thiếu secrets/ca_token hay secrets/smtp_pass, bổ sung như mục 3)
ls -la secrets/

# 4. Build lại image mới (bao gồm frontend Vite + backend) và khởi động lại
docker compose up -d --build
docker compose ps
docker compose logs --tail=50 api web
```

Backend chạy `migrate_db()` idempotent tự động bổ sung bảng/cột còn thiếu (`is_active`, `templates`, …) và seed thêm 5 template W8 mà không đụng dữ liệu cũ. Mở trình duyệt kiểm tra đủ các màn hình `/jobs`, `/todos`, `/workflows`, `/workflows/new`, và thử mở một tài liệu cũ.

---

## 7. Dùng tên miền thật / Public HTTPS & Email SMTP

### Đổi IP / tên miền truy cập

1. **Chứng thư máy chủ:**
   - Nếu chạy nội bộ bằng tên miền (ví dụ `esign.smart-rail.vn`): cấp lại cert với SAN mới:
     ```bash
     ./pki/ca.sh server server esign.smart-rail.vn 192.168.1.66
     sudo chown root:root /opt/esign/pki-data/server/server.key
     sudo chmod 600 /opt/esign/pki-data/server/server.key
     docker compose restart caddy
     ```
   - Nếu chạy public trên Internet có tên miền trỏ về IP VPS và mở port `80`/`443` công khai: có thể cấu hình site block tên miền trong [Caddyfile](deploy/caddy/Caddyfile) dùng ACME tự động của Caddy (bỏ chỉ thị `tls /etc/caddy/certs/...` trong block HTTPS nếu để Caddy tự xin Let's Encrypt), lưu ý giữ nguyên block phục vụ `/pki/*` trên HTTP `:80` để chữ ký PDF giữ tương thích CRL.
2. Cập nhật `APP_BASE_URL=https://<DOMAIN_MỚI>` trong `.env` và `docker compose up -d api`.

### SMTP Email

- Đặt mật khẩu email vào `secrets/smtp_pass` (quyền `400`, chủ `10004:10004`), không khuyến nghị lưu plaintext trong `.env`.
- `SMTP_HOST` phải khớp CN/SAN trên chứng chỉ TLS của mail server (hệ thống luôn bật `CERT_REQUIRED` + `check_hostname = True`).

---

## 8. Vận hành định kỳ (CRL, Backup & Khôi phục)

### Tự động làm mới `int.crl` mỗi 7 ngày (không cần `root.key`)

Tạo file `/etc/esign/int_pass` quyền `600` thuộc `root`:

```bash
sudo mkdir -p /etc/esign && sudo chmod 700 /etc/esign
sudo sh -c 'umask 077; read -r -s -p "INT_PASS: " P; echo; printf "%s" "$P" > /etc/esign/int_pass'
```

Thêm cron root (`sudo crontab -e`):

```cron
0 3 * * 0 PKI_DIR=/opt/esign/pki-data INT_PASS_FILE=/etc/esign/int_pass /opt/esign/deploy/scripts/renew_crl.sh >> /var/log/esign-crl.log 2>&1
```

### Backup đầy đủ (Database + PKI + Cấu hình + Volume tệp `api-data`)

> Script [backup.sh](deploy/scripts/backup.sh) tự động đóng gói `pki-data` (trừ `root.key`), `db.sql` (dump PostgreSQL), `.env`, `docker-compose.yml`, `Caddyfile` và mã hóa AES-256 (`gpg`/`age`/`openssl`). Khi chạy trên Docker Compose, bạn nên sao lưu **kèm** named volume `esign_api-data` (chứa `/data/files`: tệp PDF/Word, phiên bản đã ký và ảnh chữ ký người dùng):

```bash
# Cách A: dùng DATA_DIR_SRC hoặc backup riêng volume api-data vào cùng thư mục lưu trữ
docker run --rm \
  -v esign_api-data:/from:ro \
  -v /var/backups/esign:/to \
  alpine tar -C /from -czf "/to/esign-files-$(date -u +%Y%m%dT%H%M%SZ).tar.gz" .

# Chạy backup DB + PKI + Config đã mã hóa (passphrase giữ tách khỏi server khi có thể)
BACKUP_PASSPHRASE_FILE=/root/backup-pass.txt /opt/esign/deploy/scripts/backup.sh /var/backups/esign
```

### Kiểm tra khôi phục bản backup

```bash
BACKUP_PASSPHRASE_FILE=/root/backup-pass.txt /opt/esign/deploy/scripts/restore.sh \
  /var/backups/esign/esign-backup-<TIMESTAMP>.tar.gz.gpg /tmp/restore-verify
```

Để phục hồi đầy đủ lên server mới: chuẩn bị `secrets/`, khôi phục `pki-data` + `esign_api-data`, khởi động `db` (`docker compose up -d db`), nạp `psql -U esign -d esign < /tmp/restore-verify/db.sql`, rồi `docker compose up -d`.

---

## 9. Xử lý sự cố thường gặp

| Triệu chứng | Nguyên nhân phổ biến & cách kiểm tra | Cách khắc phục |
| --- | --- | --- |
| Container `api` / `signer` / `ca` / `db` exited khi boot | Thiếu file trong `secrets/` hoặc sai ACL cho UID `10004`/`10002`/`10005`/`70` | Chạy `docker compose logs <service>`; kiểm tra `getfacl secrets/*` và `chown` đúng như mục 3 |
| `Ký số` bị từ chối với lỗi CRL | `int.crl` hoặc `root.crl` quá hạn, hoặc chưa cập nhật sau khi thu hồi cert | Chạy thủ công `./deploy/scripts/renew_crl.sh` (hoặc cấp lại `root.crl` ở máy offline) |
| Đăng nhập xong vẫn quay lại màn login / lỗi `403` CSRF | Truy cập qua HTTP thường (`http://...`) khi `.env` đang bật `COOKIE_SECURE=true`, hoặc truy cập sai host/Origin | Bắt buộc dùng `https://...`; chỉ tạm đặt `COOKIE_SECURE=false` nếu test nội bộ không TLS |
| `413 Content Too Large` khi tải PDF lên | Tệp > 25 MB (giới hạn chung tại [Caddyfile](deploy/caddy/Caddyfile), [nginx.conf](frontend/nginx.conf) và [config.py](backend/app/config.py)) | Nén PDF hoặc tăng đồng bộ `max_size`, `client_max_body_size` và `MAX_UPLOAD_BYTES` |
| Trang quy trình (`/jobs`, `/workflows`) trắng hoặc `404` khi F5 | Cache bản build `web` cũ trước W7/W8 | Chạy `docker compose up -d --build web caddy` và Ctrl+F5 trình duyệt |
