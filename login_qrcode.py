"""
QR 码登录工具。

一行命令完成扫码登录，无需手动复制 Cookie。
自动保存完整凭证（含 ac_time_value），后续自动刷新无需再次登录。

青龙等无头环境：
    复制打印的链接到本地浏览器打开 → 手机扫码 → 脚本自动完成

用法:
    python login_qrcode.py
"""

import asyncio

from bilibili_api.login_v2 import QrCodeLoginEvents

from bilibili_lottery.paths import DATA_ROOT
from bilibili_lottery.qr_login import QrLoginSession
from bilibili_lottery.redact import sanitize_error
from bilibili_lottery.utils import credential_to_dict, save_credential

QR_CODE_FILE = DATA_ROOT / "qrcode.png"


async def _save_qr_image(qr: QrLoginSession):
    with open(QR_CODE_FILE, "wb") as f:
        f.write(qr.get_qrcode_png())
    print(f"二维码图片: {QR_CODE_FILE}")


async def main():
    print("正在获取二维码...")
    qr = QrLoginSession()
    await qr.generate_qrcode()
    await _save_qr_image(qr)

    # 登录链接（浏览器打开→手机扫码 或 直接用 B 站 App 扫码）
    url = qr.get_login_url()
    if url:
        print(f"登录链接: {url}")
        print("  浏览器打开链接 → 显示二维码 → 手机 App 扫码\n")
    else:
        print("")

    # 轮询扫码状态
    last_event = None
    while True:
        await asyncio.sleep(1.5)
        try:
            status = await qr.check_state()
        except Exception as e:
            print(f"\n登录失败: {sanitize_error(e)}")
            print("正在重新生成二维码...")
            try:
                await qr.generate_qrcode()
                await _save_qr_image(qr)
                new_url = qr.get_login_url()
                if new_url:
                    print(f"新链接: {new_url}")
            except Exception as gen_err:
                print(f"重新生成二维码失败: {sanitize_error(gen_err)}")
                await asyncio.sleep(3)
            last_event = None
            continue

        if status == QrCodeLoginEvents.DONE:
            print("\n✅ 登录成功！")
            break
        elif status == QrCodeLoginEvents.TIMEOUT:
            print("二维码已过期，重新生成...")
            await qr.generate_qrcode()
            await _save_qr_image(qr)
            url = qr.get_login_url()
            if url:
                print(f"新链接: {url}")
            last_event = None
            continue
        elif status == QrCodeLoginEvents.CONF:
            if last_event != "CONF":
                print("已扫码，请在手机上确认登录...")
        elif status == QrCodeLoginEvents.SCAN:
            if last_event != "SCAN":
                print("等待扫码...")
        last_event = status.name if hasattr(status, "name") else str(status)

    cred = qr.get_credential()
    saved_path = save_credential(credential_to_dict(cred))

    if saved_path:
        print(f"   凭证已保存到 {saved_path}")
    else:
        print("   凭证已生成，但未写回文件（BILI_CREDENTIAL_JSON 生效）")
    if cred.ac_time_value:
        print("   后续自动刷新，无需再次登录")
    else:
        print("⚠ 未获取到自动刷新令牌，Cookie 过期后需重新扫码登录")


if __name__ == "__main__":
    asyncio.run(main())
