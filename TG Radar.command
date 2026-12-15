#!/bin/zsh
set -eu
cd "${0:A:h}"

if [[ ! -x venv/bin/python ]]; then
    print 'Сначала установите зависимости по инструкции в docs/reminders.md.'
    exit 1
fi

url="http://127.0.0.1:8550"
if /usr/sbin/lsof -nP -iTCP:8550 -sTCP:LISTEN >/dev/null 2>&1; then
    print "Порт 8550 уже занят. Если TG Radar запущен, откройте $url"
    exit 1
fi

print "TG Radar откроется в браузере. Для уведомлений оставьте это окно открытым."
print "Чтобы остановить TG Radar, нажмите Ctrl+C."
(
    for attempt in {1..60}; do
        if /usr/bin/curl --noproxy '*' -fsS --max-time 1 "$url/notify/key" >/dev/null 2>&1; then
            /usr/bin/open "$url/#/dashboard/reminder"
            break
        fi
        sleep 0.5
    done
) &
exec ./venv/bin/python app.py --web-push
