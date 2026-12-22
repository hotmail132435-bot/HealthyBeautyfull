# HealthBeauty · Bản đồ dự án

Dashboard tiếng Việt dựa trên `HealthBeauty · Bản đồ dự án 1.html`: 16 module theo
ba track, tìm kiếm/lọc roadmap, xem docs và skills, giải thích cấu trúc repo, đổi
trạng thái draft → active → frozen. Trạng thái module được lưu trong SQLite.

## Stack

- Python 3.13+: API và phục vụ bản build tĩnh, dùng thư viện chuẩn.
- Node.js 22+: phục vụ frontend khi phát triển và build giao diện bằng API chuẩn của Node (không có runtime dependency; chỉ dùng `@biomejs/biome` trong `devDependencies` để lint cục bộ).
- Docker Compose: chạy app cùng volume lưu trạng thái.
- GitHub Actions: test Python/Node, build và phát hành image lên GitHub Container Registry.

## Chạy phát triển trên Windows

Mở hai terminal ở thư mục project.

Terminal 1:

```powershell
py -m backend.server
```

Terminal 2:

```powershell
npm run dev
```

Mở <http://localhost:5173>. Node dev server phục vụ frontend và chuyển tiếp `/api`
tới Python tại cổng 8000. Cần cài Python và Node.js 22; mặc định SQLite được lưu
ở `data/status.sqlite3`.

Build giao diện tĩnh:

```powershell
npm test
npm run build
```

Sau khi build, Python API cũng phục vụ giao diện tại <http://localhost:8000>.

## Chạy bằng Docker

```powershell
docker compose up --build
```

Mở <http://localhost:8080>. Compose lưu trạng thái trong named volume
`healthbeauty-state`; API health check tại `/api/health`.

## Kiểm thử và lint

```powershell
py -m unittest discover -s tests -v
npm test
npm run build
```

GitHub Actions chạy test Python/Node, build giao diện và build Docker image cho pull request. Push lên
nhánh `main` hoặc tag `v*` sẽ phát hành image tới `ghcr.io/<owner>/<repository>`.

Cài đặt và chạy linter cục bộ (dev-only: `ruff` cho Python — `--group` cần `pip >= 25.1`, `@biomejs/biome` cho JS/CSS; chưa bật trên CI):

```powershell
py -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install --group dev
.venv\Scripts\ruff.exe check backend src tests

npm ci
npm run lint
```

## Cấu trúc ứng dụng

- `backend/`: Python API, kiểm tra trạng thái module và lưu SQLite.
- `frontend/`: giao diện HTML/CSS/JavaScript, dữ liệu roadmap dùng chung với API.
- `scripts/`: Node.js dev server, build và kiểm tra dữ liệu.
- `.github/workflows/ci-cd.yml`: pipeline CI/CD.
- `Dockerfile`, `compose.yaml`: image đa giai đoạn và cấu hình chạy local.
- `src/`, `dbt/`, `evals/`, `ops/`, `tests/`, `docs/`, `skills/`: khung project theo roadmap.

Mỗi module đang mô tả 7 file tài liệu chuẩn cùng thư mục `notes/` cho tài liệu
riêng của module. Một số tên skill và nội dung docs trong sơ đồ là roadmap, chưa
phải implementation hoàn chỉnh.
