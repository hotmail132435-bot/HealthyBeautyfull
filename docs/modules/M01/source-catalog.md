# M01 — Danh mục nguồn dữ liệu (`source-catalog`)

Module M01 quản lý danh sách nguồn được phép nạp vào hệ thống (`src/infrastructure/sources/catalog.json`). Mọi quy trình ingestion ở M02 phải đi qua `require_approved_source()` và bị chặn nếu nguồn chưa tồn tại hoặc không có trạng thái `approved`.

## Quy ước phân hạng và quyết định

- **`trust_tier`:**
  - `tier_1`: nguồn chính thức từ cơ quan quản lý y tế/chính phủ hoặc cơ sở dữ liệu chuẩn hóa quốc tế (FDA, NIH/NLM, WHO).
  - `tier_2`: tài liệu chuyên môn hoặc nguồn tham khảo thứ cấp đã kiểm chứng.
  - `tier_3`: nguồn mở chưa thẩm định độ tin cậy (không tự động duyệt).
- **`decision`:** `approved` (được phép nạp), `pending` (đang rà soát điều khoản), `rejected` (từ chối).

## Hồ sơ nguồn đã thẩm định

### `openfda_drug_label` — openFDA Drug Product Labeling

| Thuộc tính | Giá trị |
|---|---|
| `source_id` | `openfda_drug_label` |
| Endpoint URL | `https://api.fda.gov/drug/label.json` |
| Điều khoản sử dụng (ToS) | `https://open.fda.gov/terms/` |
| Tóm tắt điều khoản | API mở của chính phủ Hoa Kỳ (dữ liệu Structured Product Labeling từ FDA). Được phép dùng cho nghiên cứu và pipeline dữ liệu trong giới hạn truy cập; không được dùng để ra quyết định lâm sàng hoặc điều trị y tế. |
| Giới hạn truy cập | `240` requests/phút; `1,000` requests/ngày (không key) hoặc `120,000` requests/ngày (có key qua biến môi trường `OPENFDA_API_KEY`); `limit <= 1000`, `skip <= 25000`. |
| Tần suất cập nhật | `weekly` (cập nhật hàng tuần từ SPL công khai). |
| Mức tin cậy (`trust_tier`) | `tier_1` |
| Quyết định (`decision`) | `approved` |
| Khóa nhận diện bản ghi | `("set_id", "version")` (`payload_sha256` dùng kiểm tra toàn vẹn nội dung; `id` và `effective_time` giữ nguyên trong JSON thô). |

## Thêm nguồn mới về sau

Khi bổ sung nguồn tiếp theo (`PubMed`, `MedlinePlus`, `WHO`), thêm một mục vào `src/infrastructure/sources/catalog.json` kèm đầy đủ URL HTTPS, tóm tắt ToS, giới hạn truy cập, tần suất cập nhật, khóa nhận diện bản ghi và kiểm tra bằng:

```powershell
py -m unittest tests.test_source_governance -v
```
