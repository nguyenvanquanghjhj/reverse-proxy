# PBL4 — Reverse Proxy & Load Balancer

Reverse proxy HTTP bằng Java 21 với Round Robin, Least Connections và Adaptive.
Ba backend dùng chung PostgreSQL và kho tệp. Mộc Store hỗ trợ tài khoản, sản phẩm,
đặt hàng, ảnh/PDF; Dashboard và Workload Console dùng để quan sát và tạo tải HTTP.

## Phần mềm cần thiết

- Windows, JDK 21 và Python 3.12 trở lên.
- Launcher tìm JDK qua `JAVA_HOME`, `PATH` hoặc `../tools/jdk21`.
- Lần đầu cần Internet để tải JDBC/PostgreSQL portable.
- Benchmark cần `python -m pip install psutil`; kiểm thử trình duyệt cần
  `python -m pip install playwright` và Microsoft Edge.
- Docker cần Engine và Compose V2; triển khai LAN cần ba máy Windows, PostgreSQL và SMB.

## Khởi chạy

Chạy các lệnh từ thư mục repository:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run.ps1 start
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run.ps1 status
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run.ps1 stop
```

Lần đầu launcher tạo PostgreSQL local ở `127.0.0.1:55434`, chạy migration, nạp danh
mục mẫu và tạo quản trị viên. Đăng nhập xem tại `.shop/admin-access.txt`;
cấu hình riêng ở `.env.store`. Các lần sau dùng lại dữ liệu hiện có.

| Giao diện | Địa chỉ |
|---|---|
| Mộc Store | http://127.0.0.1:8080/shop |
| Quản trị | http://127.0.0.1:8080/admin |
| Dashboard | http://127.0.0.1:8080/__proxy/dashboard |
| Workload Console | http://127.0.0.1:8080/workload |

Kiểm tra phụ thuộc bằng `python scripts/store.py dependencies`.
`store.py stop` chỉ dừng JVM; `run.ps1 stop` dừng thêm PostgreSQL local.
Với database quản lý riêng, dùng `run.ps1 -Action start -EnvFile <private-env>`;
chuẩn bị schema trước bằng `store.py --env-file <private-env> setup --seed --admin`.

## Build và kiểm thử

Dừng JVM ứng dụng trước khi build:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test.ps1
python -B -m unittest discover -s scripts/ops -p "test_*.py" -v
python -B scripts/test_http_load.py
python -B scripts/testing/store_integration.py
```

Bài tích hợp dùng cluster PostgreSQL, cổng và dữ liệu QA riêng rồi thu hồi khi xong.
Thêm `--browser --operations --streaming` để kiểm tra trình duyệt và các chế độ nâng cao;
chúng cần `psutil`. Maven có thể chạy `mvn -B --no-transfer-progress -Pshop test` với JDK 21.

## Benchmark

```powershell
python -B scripts/benchmark/benchmark_runner.py
$QaEnv = Read-Host 'Đường dẫn tệp cấu hình database QA riêng'
python -B scripts/benchmark/store_runner.py --env-file "$QaEnv"
```

Lệnh đầu đo tải mô phỏng qua proxy và ba JVM. Lệnh sau đo catalog, đặt hàng và PDF
trong schema QA riêng. Chạy tuần tự, dùng cùng cấu hình khi so sánh thuật toán.
Kết quả mặc định nằm trong `target/test-results/latest/` và
`target/benchmark-results/latest/`; mỗi công cụ thay kết quả cũ của chính nó.
Chỉ dùng `--out <thư-mục-mới>` khi muốn giữ riêng một lượt; đích đã tồn tại bị từ chối.
Java ghi XML/log cố định tại `target/test-reports/`.

## Docker và LAN

Docker dùng [compose.yaml](deploy/compose/compose.yaml). Tạo `.env` riêng từ
[.env.example](deploy/compose/.env.example), điền mật khẩu và token ngẫu nhiên, rồi:

```powershell
cd deploy/compose
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose stop
```

LAN: máy 1 chạy proxy, B1, PostgreSQL và SMB; máy 2 chạy B2; máy 3 chạy B3.
Build rồi dùng `python deploy/lan/package.py --out <gói.zip-ngoài-repository>`;
giải nén cùng gói trên ba máy. Chạy `python deploy/lan/windows_nodes.py --help`.
Dùng `configure` với vai trò `MAIN`, `BACKEND2`, `BACKEND3`, ba IPv4 qua `--hosts`,
JDBC qua `--db-url`, kho chung qua `--files` và thư mục cấu hình riêng qua `--directory`.
Máy 2/3 dùng UNC SMB của máy 1. Nhập cùng tài khoản DB, origin và probe token;
cho phép đúng IP qua firewall, PostgreSQL và quyền SMB. Chạy `preflight`, rồi
`start` trên từng máy và `status` ở máy 1; `stop` dừng từng vai trò.
Cửa hàng ở `http://<IP-máy-1>:8080/shop`; Dashboard chỉ trên máy 1 tại
`http://127.0.0.1:9090/__proxy/dashboard`. Dừng hai backend từ xa trước máy 1.

PDF Lab là tùy chọn riêng, mặc định tắt. Muốn thử streaming trên LAN, tạo kho QA
riêng (ví dụ `D:\PBL4\lan-pdf-qa`) và share chỉ đọc cho Backend 2/3; không đặt
kho này trong hoặc dùng chung `SHOP_FILES_DIR`. MAIN đặt
`PBL4_LARGE_FILES_ROOT` trỏ tới thư mục local và `PBL4_PDF_LAB_ENABLED=true`;
Backend 1 dùng cùng đường dẫn local, Backend 2/3 đặt
`PBL4_LARGE_FILES_ROOT=\\<IP-máy-1>\<tên-share-QA>`. Khi cấu hình MAIN mới,
`windows_nodes.py` tự bật streaming và bulkhead giới hạn khi PDF Lab được opt-in.
Với cấu hình đã tồn tại, cập nhật `node.env` trên từng máy và
`proxy.streaming.enabled=true`, `proxy.pdf.bulkhead.max.inflight=8` trong
`proxy.properties` của MAIN, rồi build/restart các node cần thay đổi. Mở Workload
từ một trong ba máy có IP được khai báo trong `backend.servers`; máy LAN khác
không được truy cập endpoint PDF Lab. Thao tác tải vẫn được cân bằng tới các
Backend.

## Bảo vệ dữ liệu

Giữ `.shop/store-postgres`, `shared-files` và `.env.store` khi cập nhật hoặc dọn build.
Không commit mật khẩu, cấu hình riêng, database, ảnh/PDF tải lên hoặc kết quả QA.
Sao lưu đồng bộ DB và tệp bằng `scripts/ops/consistent_bundle.py` sau khi dừng mọi
writer; xem `--help`. Chỉ phục hồi vào database và thư mục tệp mới.
Docker dùng named volume; `down -v` sẽ xóa dữ liệu. PostgreSQL và SMB là điểm lỗi đơn.
HTTP thuần chỉ dùng trong LAN tin cậy; triển khai qua mạng không tin cậy cần HTTPS.
