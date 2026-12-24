# Classic Outlook batch mailer

Use this Windows desktop app with an Excel or UTF-8 CSV roster exported by Postbird. The first row must contain column headers. Choose the name column and one or more email columns. Each distinct address gets its own message.

Install Python 3.10 or later with Tkinter. Run `启动-Windows.bat`. Run `安装Excel支持.bat` for Excel imports. Importing a Word document requires desktop Microsoft Word. An existing UTF-8 HTML template can be used without Word. Replace a fixed greeting with `Dear {{salutation}},` to use the selected prefix and each recipient's name.

Create a batch outside the Git checkout. Preview the messages, send a test to an address you can check, and verify the From address and the sending account's Sent Items copy. The app requests separate confirmation for bulk sending. Reopen the same batch directory to resume with its existing sending records.

[简体中文使用说明](使用说明.txt)
