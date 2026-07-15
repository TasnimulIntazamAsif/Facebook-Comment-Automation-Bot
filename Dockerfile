# একটি লাইটওয়েট অফিশিয়াল পাইথন ইমেজ ব্যবহার করা হচ্ছে
FROM python:3.11-slim

# কন্টেইনারের ভেতরে এনভায়রনমেন্ট ভেরিয়েবল সেট করা (যাতে পাইথন আউটপুট লাইভ দেখা যায়)
ENV PYTHONUNBUFFERED=1

# সিস্টেম ডিপেন্ডেন্সি এবং ADB (Android Debug Bridge) ইনস্টল করা
RUN apt-get update && apt-get install -y --no-install-recommends \
    android-tools-adb \
    libgl1-mesa-glx \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# কন্টেইনারের ভেতরে ওয়ার্কিং ডিরেক্টরি সেট করা
WORKDIR /app

# প্রথমে ডিপেন্ডেন্সি ফাইল কপি করা (ক্যাশিং অপ্টিমাইজেশনের জন্য)
COPY requirements.txt .

# পাইথন লাইব্রেরিগুলো ইনস্টল করা
RUN pip install --no-cache-dir -r requirements.txt

# আপনার মেইন স্ক্রিপ্ট ও প্রজেক্টের বাকি ফাইল কন্টেইনারে কপি করা
COPY . .

# ডকার চালু হওয়ার সাথে সাথে স্ক্রিপ্ট রান করার কমান্ড
CMD ["python", "facebook_comment_automation.py"]
CMD ["python", "whatsapp_message_reader.py"]