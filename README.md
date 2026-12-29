# 课代表收作业语音播报器

Windows 小工具:到点**全屏闪红提示** + **中文语音播报**,提醒各组组长收作业。
免安装,下载一个 `.exe` 双击就能跑(Windows 10/11 64 位)。

## 下载

到本仓库的 **Releases** 页面下载 `HomeworkVoiceAnnouncer.exe`:
https://github.com/eastyou/homework-voice-announcer/releases/latest

> exe 没有数字签名,首次运行 Windows SmartScreen 可能拦截:点「更多信息」→「仍要运行」。

## 功能

- **大字体高对比界面**:深红底 + 亮黄字,窗口置顶,教室后排也看得清
- **多时间点定时播报**:可设多个时间点(HH:MM,如 `07:55`、`13:45`),到点全屏闪红(约 1.4Hz)+ Windows 原生中文语音(SAPI5)播报,文案可自定义,如「请各组组长收齐语文作业，交到讲台」
- **时间表与文案增删改**:界面里直接改,存本地 `config.json`(exe 同目录),重启不丢
- **立即试听**按钮、**全屏提示测试**按钮
- **最小化到托盘**:关闭窗口默认缩到右下角托盘,到点照样播报;托盘菜单可显示窗口/试听/退出
- **可选开机自启**(写当前用户注册表 Run 键,不需要管理员权限)
- 语速、音量、播报次数、全屏秒数、是否闪红、是否置顶都可调

## 首次运行没声音?装中文语音包

程序用的是 Windows 自带的中文语音(SAPI5)。如果系统没装中文语音,会读不准或没声:

**Windows 11**
1. 打开「设置 → 时间和语言 → 语音」
2. 在「管理语音」处点「添加语音」
3. 搜索并安装「中文(简体,中国)」(Microsoft Huihui / Yaoyao 任选其一)
4. 装完重启本程序,点「立即试听」验证

**Windows 10**
1. 打开「设置 → 时间和语言 → 语音」
2. 「管理语音 → 添加语音」,安装「中文(简体,中国)」
3. 重启本程序试听

另外检查:系统音量没静音、输出设备选对(教室音箱/投影仪 HDMI 音频)。

## 配置文件

`config.json` 存在 exe 同目录(目录不可写时退回 `%APPDATA%\HomeworkVoiceAnnouncer\`)。
一般不用手改,界面里改完自动保存。示例:

```json
{
  "schedules": [
    {"time": "07:55", "text": "请各组组长收齐语文作业，交到讲台", "enabled": true},
    {"time": "13:45", "text": "请各组组长收齐数学作业，交到讲台", "enabled": true}
  ],
  "settings": {"rate": 175, "volume": 100, "repeat": 2, "flash_enabled": true,
               "flash_seconds": 60, "topmost": true, "minimize_to_tray": true,
               "autostart": false}
}
```

## 开发与打包

源码 `main.py`(Python + tkinter + pyttsx3 + pystray)。本地运行:

```bat
pip install -r requirements.txt
python main.py
```

exe 由 GitHub Actions 在 `windows-latest` 上用 PyInstaller 编译
(`--onefile --windowed`),见 `.github/workflows/build-windows.yml`,
构建后自动上传到 Release。本地打包同理:

```bat
pip install pyinstaller
pyinstaller --onefile --windowed --name HomeworkVoiceAnnouncer main.py
```

单元测试:`python -m unittest discover -s tests -v`

## License

MIT
