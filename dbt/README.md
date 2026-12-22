# dbt — Chuyển đổi dữ liệu openFDA (M03–M05)

Luôn chuyển đổi dữ liệu theo hướng nguồn JSONL (`data/raw/` hoặc fixture) → `models/staging/` → `models/marts/`.

## Cấu trúc hiện có

- `dbt_project.yml`: cấu hình project `healthbeauty`, biến `raw_records_path` mặc định trỏ tới `tests/fixtures/openfda_dbt_sample.jsonl`.
- `profiles.yml`: profile `duckdb` đọc đường dẫn DB từ `env_var('DBT_DUCKDB_PATH', 'data/warehouse/healthbeauty.duckdb')` (không bao giờ ghi mật khẩu trực tiếp trong file này).
- `requirements.txt`: khóa phiên bản `dbt-core==1.12.8` và `dbt-duckdb==1.12.0`.
- `models/staging/stg_openfda_drug_labels.sql` (`view`): grain **1 bản ghi SPL hợp lệ (`record_key`)**; đọc JSONL chịu lỗi (`ignore_errors=true`), ép kiểu `effective_date`, gắn `has_openfda_metadata` và `has_warnings` mà không làm rơi bản ghi thiếu nhánh `openfda`.
- `models/marts/mart_drug_labels.sql` (`table`): grain **1 `set_id` nhãn thuốc mới nhất** (`SCD Type 1`, kèm `label_version_count`); chuẩn hóa các cột cắt lát (`manufacturer_name`, `product_type`, `route`) từ `NULL`/rỗng sang `'unknown'`.
- `tests/`: kiểm tra đếm/khớp `set_id`, chọn phiên bản mới nhất, cột cắt lát không rỗng, không rò rỉ `api_key`, và 2 cảnh báo (`warn`) cho dòng JSON hỏng hoặc `effective_time` chưa parse được thành ngày.

## Cài đặt môi trường `.venv-dbt` (Python 3.13 trên Windows)

Vì lệnh `py` mặc định của máy đang trỏ Python 3.15 (chưa có hỗ trợ `dbt`), tạo môi trường ảo riêng bằng đường dẫn đầy đủ tới Python 3.13:

```powershell
& "$env:LOCALAPPDATA\Python\pythoncore-3.13-64\python.exe" -m venv .venv-dbt
.venv-dbt\Scripts\python.exe -m pip install --upgrade pip
.venv-dbt\Scripts\python.exe -m pip install -r dbt\requirements.txt
.venv-dbt\Scripts\python.exe --version
.venv-dbt\Scripts\dbt.exe --version
```

## Chạy và kiểm thử cục bộ

Tạo thư mục lưu DuckDB cục bộ (chỉ cần lần đầu nếu chưa có):

```powershell
New-Item -ItemType Directory -Force -Path data\warehouse | Out-Null
```

1. **Chạy offline trên fixture mẫu (`tests/fixtures/openfda_dbt_sample.jsonl`):**

```powershell
.venv-dbt\Scripts\dbt.exe debug --project-dir dbt --profiles-dir dbt
.venv-dbt\Scripts\dbt.exe build --project-dir dbt --profiles-dir dbt
```

2. **Chạy trên dữ liệu thật đã lấy từ M02 (`data/raw/openfda_drug_label/records.jsonl`):**

```powershell
.venv-dbt\Scripts\dbt.exe build --project-dir dbt --profiles-dir dbt --vars '{"raw_records_path": "data/raw/openfda_drug_label/records.jsonl"}'
```
