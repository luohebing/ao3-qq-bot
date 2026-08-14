$ErrorActionPreference = "Stop"
Invoke-WebRequest -UseBasicParsing -Proxy "http://127.0.0.1:7890" "https://archiveofourown.org/" | Select-Object StatusCode
