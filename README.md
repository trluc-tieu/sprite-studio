# Sprite Studio

Công cụ tạo animation sprite cho game từ một ảnh nhân vật, chạy trên ComfyUI ở máy bạn.
Hiện có: **trình thiết lập** (kiểm tra máy, báo thiếu, cài bổ sung). Phần tạo animation sẽ làm tiếp.

## Chạy

Windows: bấm đúp `run.bat`. Lần đầu nó tự tạo môi trường Python và cài thư viện, sau đó mở
http://127.0.0.1:7860 trong trình duyệt. Cần Python 3.11 trở lên.

Người khác trong mạng LAN vào bằng `http://<IP máy bạn>:7860`. Các nút cài đặt chỉ bấm được trên chính máy chạy công cụ.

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

## Đổi mô hình hay thêm tính năng

Sửa `app/setup/manifest.yaml`. Lần mở sau, mọi máy sẽ thấy phần còn thiếu và được nhắc cài.

## Phát triển

```
python -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q tests
```

Mã nguồn node và workflow SpriteKiln (GPL-3.0) được tải về lúc cài, không nằm trong thư mục này.
