# Sprite Studio

Công cụ tạo animation sprite cho game từ một ảnh nhân vật, chạy trên ComfyUI ở máy bạn.
Gồm hai trang:

- **Tạo animation** (`/animate`): tạo nhân vật từ một ảnh, chọn hành động (đi, chạy, chém, niệm phép...), góc nhìn, số bản;
  công cụ xếp hàng chạy trên ComfyUI, hiện xem trước, cho chọn bản đẹp nhất và xuất **Godot SpriteFrames (.tres)**
  hoặc gói chung (từng frame PNG, sprite sheet + JSON kiểu Aseprite, GIF).
  Trước khi tạo animation, công cụ vẽ lại nhân vật đúng góc nhìn và dáng đứng tự nhiên (bỏ T-pose) bằng FLUX.2 klein;
  có thể xem trước và vẽ lại tư thế này. Độ mượt x2/x3 tăng số frame sprite.
- **Xem tổng hợp** (`/viewer`): xem từng animation to, có tua frame, đổi tốc độ, bóng frame trước, đường chân;
  chế độ **Chuỗi** chạy nối các animation để xem độ liền mạch; **Sân thử** điều khiển nhân vật bằng phím
  (←/→ đi, Shift chạy, W nhảy, J tấn công, K phép, H bị đánh, L gục).
- **Thiết lập** (`/`): kiểm tra máy, báo thiếu, cài bổ sung.

## Chạy

Windows: bấm đúp `run.bat`. Lần đầu nó tự tạo môi trường Python và cài thư viện, sau đó mở
http://127.0.0.1:7860 trong trình duyệt. Cần Python 3.11 trở lên.

Cập nhật bản mới từ GitHub: đóng cửa sổ `run.bat`, bấm đúp `update.bat`, rồi mở lại `run.bat`.

Người khác trong mạng LAN vào bằng `http://<IP máy bạn>:7860`. Các nút cài đặt chỉ bấm được trên chính máy chạy công cụ.

## Chạy trên Google Colab (song song với bản trên máy)

Dùng khi máy yếu, đang tắt, hoặc muốn GPU mạnh hơn. Cần Colab có compute unit trả phí (Pro/Pro+, hoặc Google AI Pro/Ultra)
và GPU L4 hoặc A100.

1. Mở notebook: https://colab.research.google.com/github/trluc-tieu/sprite-studio/blob/main/notebooks/SpriteStudio_Colab.ipynb
   (repo private: lần đầu Colab sẽ xin quyền đọc GitHub; hoặc tải file `notebooks/SpriteStudio_Colab.ipynb` rồi File → Upload notebook).
2. Làm theo phần "Cần chuẩn bị" ở đầu notebook (chọn GPU, thêm secret `GITHUB_TOKEN`).
3. Runtime → Run all, rồi bấm link ở ô cuối để mở Sprite Studio.

Mô hình, nhân vật và kết quả lưu ở `MyDrive/SpriteStudio` trên Google Drive, nên chỉ tải mô hình một lần.
Thư viện trên Colab tách riêng với thư viện trên máy; muốn đem kết quả về thì tải zip hoặc xuất Godot như bình thường.

Lệnh dùng trình thiết lập không cần giao diện: `python -m app.cli scan` và `python -m app.cli install --yes`.

## Trình thiết lập làm gì

1. Tìm ComfyUI: đọc cấu hình đã lưu, cấu hình của ComfyUI Desktop, các thư mục thường gặp. Không thấy thì cho nhập đường dẫn.
2. Đọc GPU/VRAM (nvidia-smi), RAM, dung lượng ổ trống và chọn cấu hình phù hợp
   (ví dụ 12 GB VRAM dùng Wan 2.2 14B GGUF Q4_K_M; RAM dưới 48 GB dùng text encoder fp8).
3. So với `app/setup/manifest.yaml`: custom node nào chưa có, mô hình nào chưa có (tìm cả trong `unet`/`diffusion_models`,
   `text_encoders`/`clip`, và các thư mục khai báo trong `extra_model_paths.yaml`).
4. Nếu ComfyUI đang chạy (cổng 8000 của Desktop hoặc 8188), hỏi `/object_info` để biết node đã nạp được chưa.
5. Bấm **Cài bổ sung**: clone node (git, hoặc tải zip nếu máy không có git), cài requirements bằng Python của ComfyUI
   nhưng giữ nguyên torch, chép workflow SpriteKiln, tải mô hình từ Hugging Face (tải tiếp khi bị ngắt, kiểm tra SHA256 nếu có).

Không xoá hay ghi đè mô hình có sẵn. Mô hình cần token Hugging Face thì đặt biến môi trường `HF_TOKEN` trước khi chạy.

## Mức phần cứng

| VRAM (GPU NVIDIA) | Mức | Ghi chú |
|---|---|---|
| từ 22 GB | Đầy đủ, chất lượng cao | Wan 14B Q8 |
| 11 đến 22 GB | Đầy đủ | Wan 14B Q4_K_M |
| 8 đến 11 GB | Nhẹ, thử nghiệm | Wan 14B Q3_K_M, nên dùng video ngắn |
| 6 đến 8 GB | Chỉ ảnh tĩnh | Tắt animation, không tải Wan |
| dưới 6 GB, không có GPU NVIDIA, RAM dưới 15 GB, hoặc ổ không đủ chỗ | Không hỗ trợ | Khoá nút cài; dùng Sprite Studio của máy mạnh qua LAN |

Ngưỡng nằm trong `profiles` của manifest. Các mức "thử nghiệm" cần chạy thử trên máy thật để chốt.

## Đổi mô hình hay thêm tính năng

Sửa `app/setup/manifest.yaml`. Lần mở sau, mọi máy sẽ thấy phần còn thiếu và được nhắc cài.

## Phát triển

```
python -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q tests
```

Mã nguồn node và workflow SpriteKiln (GPL-3.0) được tải về lúc cài, không nằm trong thư mục này.
