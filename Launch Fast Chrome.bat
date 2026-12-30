@echo off
start "" "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 --user-data-dir="%~dp0.jarvis_chrome_profile" --no-first-run --no-default-browser-check
