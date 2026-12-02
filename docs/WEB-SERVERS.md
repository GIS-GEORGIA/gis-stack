# Web სერვერი: Caddy, Nginx ან გარე proxy

gis-stack-ის წინ დგას ერთი შესასვლელი (`/`, `/geoserver`, `/mapproxy/`, `/qgis/`, `/apps/`). აირჩევ ერთ-ერთს და მოგვიანებით შეცვლი.

| `web_server` | რას ნიშნავს |
|---|---|
| `caddy` (ნაგულისხმევი) | Caddy, ავტომატური HTTPS სამივე სამიზნეზე |
| `nginx` | Nginx იგივე მარშრუტებით |
| `external` | gisstack proxy-ს არ მართავს; შენი web სერვერი / Ingress დგას წინ |

## რომელი ავირჩიო

- **Caddy**: თუ გინდა Let's Encrypt დამატებითი მოწყობის გარეშე (Compose-ზე და Kubernetes-ზეც), HTTP/3.
- **Nginx**: თუ გუნდი Nginx-ს იცნობს, საკუთარი სერტიფიკატი გაქვს, გჭირდება proxy-ის ლოდინის დროისა და მოთხოვნის ზომის მართვა ან (native) საკუთარი server ბლოკები.
- **external**: თუ უკვე გაქვს load balancer, Ingress ან სხვა proxy.

## კონფიგურაცია

```json
{
  "web_server": "nginx",
  "domain": "gis.example.ge",
  "tls": "internal",
  "nginx": {"cert_file": "", "key_file": "", "tls_secret": "", "proxy_timeout_s": 300, "max_body_mb": 1024}
}
```

ძველი კონფიგურაციები უცვლელად მუშაობს: `web_server`-ის გარეშე გადაწყვეტს კომპონენტის მონიშვნა (`caddy` ჩართული → `caddy`, გამორთული → `external`). `schema_version` არის 3, ამიტომ ძველი პროგრამა ახალ ფაილს უარყოფს.

## HTTPS

| `tls` | Caddy | Nginx |
|---|---|---|
| `internal` | Caddy-ს შიდა CA | თვითხელმოწერილი სერტიფიკატი (825 დღე; ვადის ბოლოს თავიდან იქმნება ინსტალაციის ან კონტეინერის გაშვებისას) |
| `auto` | Let's Encrypt, ყველა სამიზნე | **native**: certbot (საჭიროა `email`; certbot-ის პირობები ავტომატურად მიიღება). **Compose**: საჭიროა `nginx.cert_file` / `key_file`. **Kubernetes**: საჭიროა `nginx.tls_secret` |
| `none` | მხოლოდ HTTP | მხოლოდ HTTP |

`nginx.cert_file` / `key_file` სერვერზე არსებული ფაილების აბსოლუტური გზებია. gisstack მათ არ ცვლის და არ აკოპირებს; Compose-ში ისინი მხოლოდ წასაკითხად მიებმება. განახლების შემდეგ Nginx გადატვირთე.

HTTPS-ის ჩართვისას HTTP მისამართი HTTPS-ზე გადამისამართდება. უცნობი host-სახელით მოთხოვნას Nginx პასუხის გარეშე ხურავს.

## მართვა

CLI:

```bash
gisstack web-server list
gisstack web-server status   -c stack.json
gisstack web-server select nginx -c stack.json          # მხოლოდ ინახავს არჩევანს
gisstack web-server select nginx -c stack.json --apply  # ცვლის გაშვებულ სტეკს (ითხოვს დადასტურებას)
gisstack web-server validate -c stack.json
gisstack web-server restart  -c stack.json              # ასევე start, stop, enable, disable
gisstack web-server logs     -c stack.json -f
```

სერვერზე SSH-ით: დაამატე `--mode ssh --ssh user@host`. `select` ცვლის `-c` ფაილს და წინა ვერსიას ინახავს `<ფაილი>.previous`-ში. ჩავარდნილი `--apply` ფაილს არ ცვლის.

ვებ დაფა: გვერდი **„web სერვერი“** (არჩევანი, დომენი, HTTPS, Nginx-ის პარამეტრები, მდგომარეობა, გაშვება / გაჩერება / გადატვირთვა, შემოწმება, ლოგები). კლასიკურ ვებ გვერდსა და Desktop GUI-ში არის სია „Web სერვერი“.

წაშლა: `gisstack clean -c stack.json --only nginx` (`--purge` სერტიფიკატებსაც შლის).

## გადართვა: რა ხდება

1. ახალი სერვერი ყენდება და მისი კონფიგურაცია მოწმდება, სანამ ძველი მუშაობს. არასწორი კონფიგურაცია არაფერს ცვლის.
2. მოწმდება პორტები. სხვა პროგრამას gisstack არ აჩერებს.
3. ძველი ჩერდება, ახალი ეშვება და მოწმდება, პასუხობს თუ არა.
4. თუ არ პასუხობს, ძველი ისევ ეშვება.
5. ძველის კონფიგურაცია და სერტიფიკატები რჩება.

გადართვისას ხანმოკლე შეფერხება გარდაუვალია. ახალი სერვერი საკუთარ სერტიფიკატს იყენებს: `internal` რეჟიმში კლიენტებს ახალი ნდობა დასჭირდებათ.

## Native (apt / dnf)

- Caddy: როგორც აქამდე. ახალი `Caddyfile` ჯერ მოწმდება; წინა ინახება `/etc/gisstack/previous/`-ში.
- Nginx: დისტრიბუტივის პაკეტი, მაგრამ საკუთარი unit `gisstack-nginx.service` და კონფიგურაცია `/etc/gisstack/nginx/`. `/etc/nginx` და `nginx.service` არ იცვლება. საკუთარი server ბლოკები: `/etc/gisstack/nginx.d/*.conf`.
- ლოგები: `journalctl -u gisstack-nginx`.
- SELinux (enforcing): Nginx-ს backend-ებთან დასაკავშირებლად სჭირდება `httpd_can_network_connect`. ინსტალერი თავისით არ რთავს:

```bash
sudo setsebool -P httpd_can_network_connect 1
```

- გადართვა ხელით: `sudo ./install.sh --only nginx,webmap` (ან `caddy,webmap`). `external` რეჟიმზე გაუშვი სრული `sudo ./install.sh`.

## Docker Compose / Podman

- ბანდლში დეპლოიდება მხოლოდ არჩეული proxy-ის სერვისი; ორივეს კონფიგურაცია დისკზე დევს, რათა ჩავარდნილი გადართვა უკან დაბრუნდეს.
- `./up.sh` ამოწმებს ახალ კონფიგურაციას, ცვლის პორტების მფლობელს და ჩავარდნისას აბრუნებს ძველ კონტეინერს. volume-ები (`pgdata`, `geoserver_data`, `caddy_data`, `nginx_state` ...) არ იშლება.
- პორტები: `.env`-ში `HTTP_PORT` / `HTTPS_PORT`.
- უკან დაბრუნება ითხოვს, რომ ბანდლი იმავე საქაღალდეში განახლდეს (CLI-ს ნაგულისხმევი `~/.gisstack/bundles/<project>`).
- `external`: ვებ რუკას gisstack არ ემსახურება (ფაილები ბანდლის `compose/webmap/`-შია შენი web სერვერისთვის). სერვისები საკუთარ პორტებზე ქვეყნდება `network.bind` მისამართზე (ნაგულისხმევად `127.0.0.1`): GeoServer 8080, MapProxy 8081, Tomcat 8081 (MapProxy-თან ერთად 8082), QGIS 8380.

## Kubernetes

- `nginx` ან `caddy` Deployment + საკუთარი Service; ცალკე Ingress controller არ ემატება.
- გადართვისას ძველი workload მხოლოდ მას შემდეგ იშლება, რაც ახალი მზადაა; PVC რჩება. `LoadBalancer`-ის გარე IP შეიძლება შეიცვალოს, ამიტომ განაახლე DNS.
- სერტიფიკატი: `tls_secret` (`kubernetes.io/tls`, მაგ. cert-manager-ისგან) ან `internal`.
- `external`: proxy არ დეპლოიდება; შენი Ingress / Gateway მიმართე `geoserver:8080`, `mapproxy:8081`, `qgis:80` სერვისებზე. მარშრუტები: `/mapproxy/` პრეფიქსის მოხსნა და `X-Script-Name: /mapproxy`; Tomcat-ის `manager` არ გამოაქვეყნო. ვებ რუკა ამ რეჟიმში კლასტერში არ ქვეყნდება.

## external რეჟიმი native-ზე

gisstack-ის `caddy` / `gisstack-nginx` ჩერდება და ითიშება. **გაითვალისწინე:** native-ზე proxy-ის გარეშე backend-ები (Tomcat, MapProxy) ყველა ინტერფეისზე უსმენს, ისევე როგორც აქამდე `caddy` გამორთულისას. დახურე ისინი firewall-ით ან `stack.env`-ში `BIND_BACKENDS=127.0.0.1`.

## პრობლემების მოგვარება

| ნიშანი | რა ვქნა |
|---|---|
| `port 80 is in use by ... (not a gis-stack web server)` | `gisstack scan -c stack.json`, გააჩერე პროგრამა ან აირჩიე `external` |
| Compose: `port is already allocated` | გაათავისუფლე პორტი ან შეცვალე `HTTP_PORT` / `HTTPS_PORT` |
| `the ... configuration is not valid` | ძველი სერვერი ხელუხლებელია; ნახე შეცდომა ლოგში, გაუშვი `web-server validate` |
| 502 Bad Gateway | backend არ მუშაობს: `gisstack status -c stack.json` |
| 413 (ფაილი ძალიან დიდია) | გაზარდე `nginx.max_body_mb` |
| 504 (დრო ამოიწურა) | გაზარდე `nginx.proxy_timeout_s` |

ქეშირება proxy-ში გამორთულია: GIS პასუხები დინამიურია; ფილების ქეშს MapProxy მართავს.
