#!/usr/bin/env bash
# Run only on the developer's Ubuntu server after updating the main Creator.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
domain=support.bnbb.tech
fail(){ echo "$*" >&2; exit 1; }
[[ $EUID == 0 ]] || fail 'Запустите через sudo bash.'
getent ahostsv4 "$domain" >/dev/null || fail "Добавьте A-запись $domain с адресом этого сервера."
command -v curl >/dev/null || apt-get install -y curl
probe(){ [[ $(curl -fsS --max-time 6 "$1/health") == creator-support-v1 ]]; }
echo 'Жду запуска службы поддержки…'
for i in {1..30}; do
  if probe http://127.0.0.1:18751 2>/dev/null; then break; fi
  sleep 2
done
probe http://127.0.0.1:18751 || fail 'Обновите @DDDCReatorBot и проверьте наличие 9117683931 в ADMIN_IDS.'
if probe "https://$domain" 2>/dev/null; then echo 'HTTPS уже работает.'; exit 0; fi
if systemctl is-active --quiet nginx; then
  conf=/etc/nginx/conf.d/creator-support.conf
  if [[ ! -e $conf ]]; then
    if nginx -T 2>/dev/null | grep -F "$domain" >/dev/null; then fail 'Для домена уже есть настройки nginx.'; fi
    [[ -d /etc/nginx/conf.d ]] || fail 'Нет каталога conf.d'
    cat > "$conf" <<'NGINX'
server {
    listen 80;
    server_name support.bnbb.tech;
    access_log off;
    client_max_body_size 2k;
    location / {
        proxy_set_header X-Real-IP $remote_addr;
        proxy_pass http://127.0.0.1:18751;
    }
}
NGINX
    if ! nginx -t || ! systemctl reload nginx; then rm -f "$conf"; fail 'Проверьте конфигурацию nginx.'; fi
  else
    grep -Fxq '    server_name support.bnbb.tech;' "$conf" || fail 'Файл конфигурации занят.'
  fi
  apt-get update -qq
  apt-get install -y certbot python3-certbot-nginx
  certbot --nginx --redirect -d "$domain"
else
  if ! command -v caddy >/dev/null; then
    if ss -Hntl '( sport = :80 or sport = :443 )' | grep -q .; then fail 'Порты 80/443 заняты другим прокси.'; fi
    apt-get update -qq
    apt-get install -y caddy
  fi
  conf=/etc/caddy/Caddyfile
  [[ -f $conf && ! -L $conf ]] || fail 'Не найден штатный Caddyfile.'
  if ! grep -Fq "$domain" "$conf"; then
    backup="$conf.before-support-$(date +%s)"
    cp -p "$conf" "$backup"
    echo "Копия конфигурации — $backup"
    cat >> "$conf" <<'CADDY'

support.bnbb.tech {
    reverse_proxy 127.0.0.1:18751 {
        header_up X-Real-IP {remote_host}
    }
}
CADDY
    if ! caddy validate --config "$conf" --adapter caddyfile || ! systemctl reload-or-restart caddy; then
      cp -p "$backup" "$conf"
      fail 'Не удалось применить настройки Caddy. Возвращена копия.'
    fi
  fi
  systemctl enable --now caddy
fi
for i in {1..20}; do
  if probe "https://$domain" 2>/dev/null; then echo "Готово. Откройте /developer в @DDDCReatorBot."; exit 0; fi
  sleep 3
done
fail 'HTTPS пока не отвечает. Проверьте DNS, порты 80/443 и выпуск сертификата.'
