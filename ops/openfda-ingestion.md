# Vận hành cục bộ — M01–M02 openFDA Drug Label Ingestion

Tài liệu này chỉ ghi lệnh chạy cục bộ trên Windows PowerShell cho lát cắt M01–M02 (chưa cấu hình deploy hay lịch chạy tự động).

## Nguồn dữ liệu và điều khoản sử dụng

- **Nguồn dữ liệu:** openFDA — Drug Product Labeling API (`https://api.fda.gov/drug/label.json`), cung cấp bởi U.S. Food and Drug Administration (U.S. FDA).
- **Trang điều khoản:** `https://open.fda.gov/terms/`
- **Lưu ý chính thức từ `open.fda.gov`** (nguyên văn từ điều khoản sử dụng):

> "Do not rely on openFDA to make decisions regarding medical care. Always speak to your health provider about the risks and benefits of FDA-regulated products."

## Xem hồ sơ nguồn (M01)

```powershell
py -m src.interfaces.cli sources list
py -m src.interfaces.cli sources show openfda_drug_label
```

## Chạy lấy mẫu raw JSON (M02)

Mặc định `--limit 100` (cho phép từ `1` đến `500` bản ghi), lưu vào `data/raw/openfda_drug_label/`:

```powershell
py -m src.interfaces.cli ingest --source openfda_drug_label
py -m src.interfaces.cli ingest --source openfda_drug_label --limit 250
```

Tùy chọn dùng API key để nâng hạn mức ngày từ `1,000` lên `120,000` requests/ngày (đọc từ biến môi trường, không ghi vào code hay URL lưu trữ):

```powershell
$env:OPENFDA_API_KEY = "your-openfda-api-key"
py -m src.interfaces.cli ingest --source openfda_drug_label --limit 100
```

Đầu ra lưu tại `data/raw/openfda_drug_label/` (đã được loại trừ trong `.gitignore` và `.dockerignore`):
- `records.jsonl`: mỗi dòng là 1 bản ghi thô giữ nguyên `payload`, kèm `source_url` (đã lọc `api_key`), `fetched_at`, `identity` (`set_id`, `version`), `payload_sha256`.
- `index.json`: chỉ mục khóa `(set_id, version)` và mã băm nội dung để chạy lại không tạo bản ghi trùng.
- `manifests/*.json`: thống kê từng lần chạy (`records_fetched`, `records_written`, `records_skipped_duplicate`).

## Kiểm tra offline và lint

```powershell
py -m unittest discover -s tests -v
.venv\Scripts\ruff.exe check backend src tests
```
