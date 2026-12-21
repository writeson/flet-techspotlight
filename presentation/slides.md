---
title: Small Mistakes, Big Images
info: |
  Docker · PHP · Dockerfile hygiene. One PHP app, seven steps, one change
  at a time.
theme: none
canvasWidth: 1920
aspectRatio: 16/9
fonts:
  sans: IBM Plex Sans
  mono: JetBrains Mono
  weights: '400,600,700'
transition: slide-left
class: dark center
---

<p class="eyebrow">Docker · PHP · Dockerfile hygiene</p>
<h1>Small Mistakes, Big Images</h1>
<p class="lede">Every mistake here builds fine. One PHP app, seven steps, one change at a time.</p>
<div class="metrics" style="max-width:1400px">
<div class="metric bad" style="--i:1"><p class="val bad">200 OK</p><p class="lbl">GET /.env on the image we start with</p></div>
<div class="metric" style="--i:2"><p class="val good">98% fewer</p><p class="lbl">known CVEs: 2,569 down to 40</p></div>
<div class="metric" style="--i:3"><p class="val good">4× smaller</p><p class="lbl">880 MB down to 213 MB, same app, same tests</p></div>
</div>

<!--
Loosely inspired by the YouTube video “Docker Image BEST Practices – From 1.1GB to 8MB”, translated to PHP. Everything in this deck was measured on the demo repo (TinyImages) on Docker Desktop, arm64, on 3 Dec 2026. Sizes are uncompressed image sizes as Docker reports them. PHP needs its interpreter at runtime, so we won’t get to single-digit megabytes like a Go binary can — and that’s fine: for PHP the biggest consequences of a sloppy Dockerfile are security, not bytes.

RUN

```bash
# before the talk (once):
docker login                # avoids Docker Hub rate limits
./setup.sh                  # generates the 250 MB test fixture
# optional: pre-build every step so nothing downloads live
for n in 1 2 3 4 5 6 7; do docker build -t demo:$n steps/$n; done
```
-->

---
class: dark between
---

<div class="head">
<p class="eyebrow">Step 1 · steps/1</p>
<h2>It builds. Tests pass. It serves pages. Ship it?</h2>
</div>
<div class="code">
<p>FROM php:8.5-apache</p>
<p>RUN apt-get update &amp;&amp; apt-get install -y git unzip</p>
<p>RUN curl -sS https://getcomposer.org/installer | php -- --install-dir=…</p>
<p>COPY . /var/www/html/</p>
<p>RUN composer install</p>
<p>RUN vendor/bin/phpunit</p>
<p>CMD apache2-foreground</p>
</div>
<div class="cards">
<div class="card" style="--i:1"><p class="num">200 OK</p><p class="what">GET /.env serves the prod DB and Stripe keys</p></div>
<div class="card" style="--i:2"><p class="num">250 MB</p><p class="what">test fixture anyone can download</p></div>
<div class="card" style="--i:3"><p class="num">2,569</p><p class="what">known CVEs, 4 critical</p></div>
<div class="card" style="--i:4"><p class="num">root</p><p class="what">the container runs as uid 0</p></div>
<div class="card" style="--i:5"><p class="num">10.5 s</p><p class="what">to stop, then SIGKILL</p></div>
</div>

<!--
This is the Dockerfile most PHP teams start from. Every number on this slide was measured on this image. Walk through each card:

- /.env: COPY . /var/www/html/ puts the entire project in Apache’s document root, and Apache serves any file it finds there.
- 250 MB: the same goes for tests/fixtures. Anyone can request it in a loop — free bandwidth DoS on your bill.
- CVEs: Trivy found 2,569 known vulnerabilities across 106 Debian packages, none from our code.
- root: whoami says root.
- Stop: shell-form CMD makes /bin/sh PID 1. It swallows the stop signal, so Docker waits out the timeout and SIGKILLs. In Kubernetes that’s 30 s per pod and in-flight requests are cut on every deploy.

Also visible (not on the card): /composer.lock and /vendor/ are served too — that means your exact dependency versions, and dev tools like PHPUnit, are on the public internet.

RUN

```bash
docker build -t demo:1 steps/1
docker image ls demo
trivy image -q --scanners vuln demo:1 | grep Total
docker run -d --rm --name web -p 8080:80 demo:1
curl -i localhost:8080/.env                                     # 200 + secrets
curl -sI localhost:8080/tests/fixtures/golden-fixtures.bin      # Content-Length: 262144000
curl -sI localhost:8080/composer.lock                           # 200
docker exec web whoami                                         # root
time docker stop -t 10 web                                     # ~10.5 s, then SIGKILL
```
-->

---
class: row
---

<div style="flex:1; display:flex; flex-direction:column; gap:32px">
<div class="head">
<p class="eyebrow">How images work</p>
<h2>Layers only ever add</h2>
</div>
<p>Every <b>RUN</b>, <b>COPY</b> and <b>ADD</b> creates an immutable layer stacked on the ones below.</p>
<p>A later <b>rm</b> doesn’t remove bytes. It adds a new layer that <i>hides</i> them. Everything underneath still gets pushed, pulled and stored.</p>
<p>That has two big consequences: <b>size you can’t delete</b>, and <b>secrets you can’t un-ship</b>.</p>
<p class="footnote">Right: the real layers of demo:6, from <span class="mono">docker history</span>.</p>
</div>
<div style="width:820px; display:flex; flex-direction:column; justify-content:center">
<div class="stack">
<div class="layer ghost" style="height:56px; --i:5"><p>RUN composer install --no-dev &amp;&amp; rm …</p><p class="sz">58 kB</p></div>
<div class="layer thin" style="height:48px; --i:4"><p>RUN composer dump-autoload &amp;&amp; phpunit</p><p class="sz">409 kB</p></div>
<div class="layer big" style="height:252px; --i:3"><p>COPY tests/fixtures/ tests/fixtures/</p><p class="sz">262 MB</p></div>
<div class="layer thin" style="height:56px; --i:2"><p>RUN composer install (with dev deps)</p><p class="sz">9.6 MB</p></div>
<div class="layer base" style="height:204px; --i:1"><p>FROM frankenphp:1-php8.5-alpine</p><p class="sz">212 MB</p></div>
</div>
</div>

<!--
This is the single most important mental model in the talk. Each instruction is a layer; layers are content-addressed tarballs; the image is the stack. The final filesystem is the union of all of them, with later layers able to hide (whiteout) files in earlier ones — but never shrink them. Bar heights are roughly proportional to size. The 262 MB layer is our test fixture: only PHPUnit needs it, the running app never touches it. The top layer deleted it, and dev dependencies, and Composer — and weighs 58 kB.

RUN

```bash
docker history demo:6      # build it first: docker build -t demo:6 steps/6
```
-->

---
class: dark
---

<div class="head">
<p class="eyebrow">The journey</p>
<h2>Seven steps, one change each</h2>
</div>
<div class="bars">
<div class="bar" style="--i:1"><p class="name">1 naive</p><div class="fill" style="width:1050px"></div><p class="size">880 MB</p></div>
<div class="bar" style="--i:2"><p class="name">2 .dockerignore</p><div class="fill" style="width:1050px"></div><p class="size">880 MB</p></div>
<div class="bar" style="--i:3"><p class="name">3 public/ docroot</p><div class="fill" style="width:1050px"></div><p class="size">880 MB</p></div>
<div class="bar" style="--i:4"><p class="name">4 layer order</p><div class="fill" style="width:1050px"></div><p class="size">880 MB</p></div>
<div class="bar" style="--i:5"><p class="name">5 alpine base</p><div class="fill" style="width:582px"></div><p class="size">488 MB</p></div>
<div class="bar" style="--i:6"><p class="name">6 rm it after</p><div class="fill" style="width:582px"></div><p class="size">488 MB</p></div>
<div class="bar" style="--i:7"><p class="name">7 multi-stage</p><div class="fill good" style="width:254px"></div><p class="size">213 MB</p></div>
</div>
<p class="footnote">Bars drawn to scale. Steps 2–4 don’t change the size at all, and they fix the scariest problems. Each step is a buildable folder: steps/1 … steps/7.</p>

<!--
Orange = still shipping build-time stuff (Composer, PHPUnit, tests, fixtures). Blue = runtime-only images. Steps 2, 3 and 4 don’t move the size at all — they fix secrets leaking over HTTP, dev tools being web-reachable, slow builds and hard-killed requests. Step 6 is the trap: the intuitive fix that changes nothing. PHP needs its runtime: the FrankenPHP base alone is 212 MB; our app is about 1 MB of it.

RUN

```bash
docker image ls demo
```
-->

---
class: ''
---

<div class="head">
<p class="eyebrow">Step 2 · steps/2</p>
<h2>COPY . . copies everything. Including .env.</h2>
</div>
<div class="cols">
<div style="flex:1">
<div class="code">
<p class="label">.dockerignore (new file, allow-list)</p>
<p class="c"># ignore everything…</p>
<p class="bad">*</p>
<p class="c"># …then add back only what the build needs</p>
<p class="ok">!composer.json</p>
<p class="ok">!composer.lock</p>
<p class="ok">!phpunit.xml</p>
<p class="ok">!public</p>
<p class="ok">!src</p>
<p class="ok">!tests</p>
</div>
<p class="footnote">Keeps out .env, auth.json, .git, a local vendor/ and node_modules. Allow-list beats deny-list: next month’s new secrets file can’t sneak in.</p>
</div>
<div style="flex:1">
<div class="code">
<p class="label">before: anyone on the internet</p>
<p>$ curl https://shop.example/.env</p>
<p class="bad">HTTP/1.1 200 OK</p>
<p class="bad">DATABASE_URL=postgres://admin:hunter2…</p>
<p class="bad">STRIPE_SECRET_KEY=sk_live_DEMO_NOT…</p>
<p class="label" style="margin-top:20px">after</p>
<p>$ curl https://shop.example/.env</p>
<p class="ok">HTTP/1.1 404 Not Found</p>
</div>
<p>Fixed the secret. But <span class="mono">/composer.lock</span>, <span class="mono">/tests/…</span> and <span class="mono">/vendor/…</span> are <b>still 200</b>.</p>
</div>
</div>

<!--
The Dockerfile in step 2 is byte-for-byte identical to step 1 — the only change is a new .dockerignore. The diff command below proves it. The build context is everything in the folder you point docker build at, unless .dockerignore excludes it. For PHP projects the usual suspects are .env, Composer’s auth.json (private registry tokens), .git (full history, including secrets that were “removed”), and a vendor/ built on your Mac. Consequence of skipping it: the prod DB password is in every registry, CI runner and node that ever held the image — and in step 1 it was literally downloadable over HTTP. Deleting the image doesn’t un-leak it: rotate the secret.

RUN

```bash
diff -ru -x fixtures -x .env steps/1 steps/2
docker build -t demo:2 steps/2
docker image ls demo
trivy image -q --scanners vuln demo:2 | grep Total
docker run -d --rm --name web -p 8080:80 demo:2
curl -i localhost:8080/.env                    # 404
curl -sI localhost:8080/composer.lock          # still 200
docker stop web
```
-->

---
class: alt
---

<div class="head">
<p class="eyebrow fix">Step 3 · steps/3</p>
<h2>Your project root is not your web root</h2>
</div>
<div class="cols">
<div style="flex:1.2">
<div class="code">
<p class="c"># official php image recipe (abridged)</p>
<p class="ok">ENV APACHE_DOCUMENT_ROOT=/var/www/html/public</p>
<p>RUN sed -ri -e "s!/var/www/html!…!g" \</p>
<p>&#160;&#160;&#160;&#160;&#160;&#160;/etc/apache2/sites-available/*.conf …</p>
<p class="ok">&#160;&amp;&amp; echo 'FallbackResource /index.php' \</p>
<p>&#160;&#160;&#160;&#160;&#160;&#160;&gt; /etc/apache2/conf-enabled/front.conf</p>
</div>
<p class="footnote">Only public/index.php is reachable. Everything else in the project is just files on disk.</p>
</div>
<div style="flex:1">
<table>
<tr><th style="width:54%">GET</th><th style="width:23%">before</th><th style="width:23%">after</th></tr>
<tr><td>/composer.lock</td><td class="was">200</td><td class="now">404</td></tr>
<tr><td>/tests/fixtures/…</td><td class="was">200</td><td class="now">404</td></tr>
<tr><td>/vendor/phpunit/…</td><td class="was">200</td><td class="now">404</td></tr>
<tr><td>/</td><td class="was">403</td><td class="now">the app</td></tr>
</table>
<p>Exposed <b>composer.lock</b> hands attackers your exact versions. Exposed <b>vendor/</b> has meant remote code execution before.</p>
</div>
</div>

<!--
Very PHP-specific and very common, especially in apps that started life on shared hosting. Three things were web-reachable before this step: composer.lock (a precise list of dependency versions to match against CVE databases), the 250 MB test fixture (anyone can pull it in a loop), and vendor/. The vendor/ one has history: old PHPUnit shipped vendor/phpunit/phpunit/src/Util/PHP/eval-stdin.php, which executed whatever PHP you POSTed to it (CVE-2017-9841). Bots still scan the internet for that path today. The fix is the documented recipe from the official php Docker image: set the DocumentRoot to public/ and route everything else through index.php.

RUN

```bash
diff -ru -x fixtures -x .env steps/2 steps/3
docker build -t demo:3 steps/3
docker image ls demo
trivy image -q --scanners vuln demo:3 | grep Total
docker run -d --rm --name web -p 8080:80 demo:3
curl -sI localhost:8080/composer.lock                        # 404
curl -sI localhost:8080/vendor/phpunit/phpunit/composer.json # 404
curl localhost:8080/                                         # the app
docker stop web
```
-->

---
class: ''
---

<div class="head">
<p class="eyebrow fix">Step 4 · steps/4</p>
<h2>Order layers from least to most likely to change</h2>
</div>
<div class="cols">
<div style="flex:1.3">
<div class="code">
<p class="c"># 1. dependencies: change rarely</p>
<p class="ok">COPY composer.json composer.lock ./</p>
<p class="ok">RUN composer install --no-scripts --no-autoloader</p>
<p class="c"># 2. big test fixtures: change rarely</p>
<p class="ok">COPY tests/fixtures/ tests/fixtures/</p>
<p class="c"># 3. source code: changes every commit</p>
<p class="ok">COPY public/ public/</p>
<p class="ok">COPY src/ src/</p>
<p class="ok">COPY phpunit.xml ./ ; COPY tests/*.php tests/</p>
<p>RUN composer dump-autoload &amp;&amp; vendor/bin/phpunit</p>
<p class="ok">CMD ["apache2-foreground"]<span class="c">   # exec form</span></p>
</div>
</div>
<div style="flex:1; justify-content:center; gap:48px">
<div class="metric" style="--i:1"><p class="val">4.6 s → 0.6 s</p><p class="lbl">rebuild after editing a file the app doesn’t use. On a real Laravel app, composer install alone is 30–90 s.</p></div>
<div class="metric" style="--i:2"><p class="val">10.5 s → 1.6 s</p><p class="lbl"><span class="mono">docker stop</span>. Before: SIGKILL, exit 137. After: Apache is PID 1 and stops gracefully.</p></div>
</div>
</div>

<!--
Two small changes, two big consequences.

1. Cache: Docker invalidates the cache from the first layer whose inputs changed, and re-runs everything after it. With COPY . . first, touching a README re-copies 250 MB, re-runs composer install and the test suite. Ordered properly, an unrelated edit is a full cache hit, and a code edit skips composer install. Our demo app has two runtime dependencies, so the numbers are small; on a real app this is minutes per CI run.
2. Signals: CMD apache2-foreground (shell form) runs /bin/sh -c apache2-foreground, so sh is PID 1 and swallows the stop signal (the php:apache image uses SIGWINCH for a graceful stop). Docker waits, then SIGKILLs; Kubernetes waits terminationGracePeriodSeconds (30 s default) per pod on every rollout, cutting in-flight requests. Exec form makes Apache PID 1.

(On the slide, “COPY phpunit.xml ./ ; COPY tests/*.php tests/” is two instructions shortened onto one line.)

RUN

```bash
diff -ru -x fixtures -x .env steps/3 steps/4
docker build -t demo:4 steps/4
docker image ls demo
trivy image -q --scanners vuln demo:4 | grep Total
# cache: edit a file the app doesn't use, then rebuild 1 vs 4
echo '# notes' > steps/1/NOTES.md && time docker build -t demo:1 steps/1
echo '# notes' > steps/4/NOTES.md && time docker build -t demo:4 steps/4
rm steps/*/NOTES.md
# signals: exec-form CMD stops gracefully
docker run -d --rm --name web demo:4 && sleep 2
time docker stop -t 10 web                    # ~1.6 s
```
-->

---
class: alt between
---

<div class="head">
<p class="eyebrow fix">Step 5 · steps/5</p>
<h2>Your base image is your attack surface</h2>
</div>
<div class="code">
<p class="bad">- FROM php:8.5-apache</p>
<p class="ok">+ FROM dunglas/frankenphp:1-php8.5-alpine</p>
<p class="bad">- RUN curl -sS https://getcomposer.org/installer | php -- …</p>
<p class="ok">+ COPY --from=composer:2 /usr/bin/composer /usr/bin/composer</p>
</div>
<div class="metrics">
<div class="metric" style="--i:1"><p class="val">880 → 488 MB</p><p class="lbl">image size</p></div>
<div class="metric" style="--i:2"><p class="val">2,569 → 40</p><p class="lbl">known CVEs (Trivy)</p></div>
<div class="metric" style="--i:3"><p class="val">106 → 8</p><p class="lbl">packages with a known CVE</p></div>
</div>
<p>The official PHP images don’t offer Apache on Alpine, so we switch to <b>FrankenPHP</b>: one binary, Caddy-based, backed by the PHP Foundation, docroot <span class="mono">public/</span> by default.</p>
<p class="footnote">Still shipping: Composer, PHPUnit and every dev dependency, our tests, and the 262 MB fixture. Still running as root.</p>

<!--
Trivy scan run on 3 Dec 2026; counts change daily as new CVEs are published, so re-run the trivy commands below before presenting. The Debian-based php:apache image carries a full OS plus Apache; with our apt-get install of git and unzip on top, that’s 106 vulnerable packages, none of which our app uses. If your team must stay on Apache or php-fpm + nginx, the same idea applies: use the -alpine variants of php-fpm and nginx. Also in this step: Composer comes from its official image rather than piping a script from the internet into php — one less unverified download in every build. Next instinct: “just delete the dev stuff at the end.” That’s step 06.

RUN

```bash
diff -ru -x fixtures -x .env steps/4 steps/5
docker build -t demo:5 steps/5
docker image ls demo
trivy image -q --scanners vuln demo:5 | grep Total
docker run --rm demo:5 whoami                 # root
docker run --rm demo:5 ls -A /app             # tests, phpunit.xml, vendor (with PHPUnit) all shipped
```
-->

---
class: dark
---

<div class="head">
<p class="eyebrow">Step 6 · steps/6</p>
<h2>“Just delete it afterwards” changes nothing</h2>
</div>
<div class="cols">
<div style="flex:1.3">
<div class="code">
<p class="label">Dockerfile (end of file)</p>
<p>RUN composer dump-autoload &amp;&amp; vendor/bin/phpunit</p>
<p class="bad">RUN composer install --no-dev \</p>
<p class="bad">&#160;&amp;&amp; rm -rf tests phpunit.xml &lt;cache&gt; composer</p>
<p class="label" style="margin-top:24px">$ docker history demo:6</p>
<p><span class="c">58kB  </span> RUN composer install --no-dev &amp;&amp; rm…</p>
<p><span class="c">409kB </span> RUN composer dump-autoload &amp;&amp; phpunit</p>
<p><span class="bad">262MB </span> COPY tests/fixtures/ tests/fixtures/</p>
<p><span class="bad">9.6MB </span> RUN composer install <span class="c">(dev deps)</span></p>
</div>
</div>
<div style="flex:1; justify-content:center; gap:32px">
<div class="metric bad" style="--i:1"><p class="val bad">488 → 488 MB</p><p class="lbl">image size after deleting the fixtures, dev deps and Composer</p></div>
<p>The delete layer weighs <b>58 kB</b>. The fixture and dev dependencies are still in the image, just hidden.</p>
<p class="muted">Cramming everything into one giant RUN works, but you lose caching and readability. There’s a better tool.</p>
</div>
</div>

<!--
This is the step most people get wrong, and the reason the “layers only add” slide matters. We ran composer install --no-dev (which removes PHPUnit and friends from vendor/), deleted the tests, the 262 MB fixture, the Composer cache and Composer itself — and the image is exactly the same size, because those bytes live in earlier layers. Every node still pulls them, and every scanner still sees them. The same mechanism is why deleting a secret in a later layer doesn’t remove it.

RUN

```bash
diff -ru -x fixtures -x .env steps/5 steps/6
docker build -t demo:6 steps/6
docker image ls demo
trivy image -q --scanners vuln demo:6 | grep Total
# 5 and 6 are the same size
docker history demo:6                         # 262MB fixture layer still there; rm layer is 58kB
```
-->

---
class: ''
---

<div class="head">
<p class="eyebrow fix">Step 7 · steps/7</p>
<h2>Build in one stage, ship from another</h2>
</div>
<div class="cols">
<div style="flex:1.3">
<div class="code">
<p class="ok">FROM dunglas/frankenphp:1-php8.5-alpine AS build</p>
<p class="c">#   …composer install, fixtures, phpunit…</p>
<p>RUN composer install --no-dev \</p>
<p>&#160;&#160;&#160;&#160;--classmap-authoritative</p>
<p>&#160;</p>
<p class="ok">FROM dunglas/frankenphp:1-php8.5-alpine</p>
<p>RUN adduser -D -H -u 10001 app &amp;&amp; chown …</p>
<p class="ok">COPY --from=build /app/vendor/ vendor/</p>
<p class="ok">COPY --from=build /app/src/ src/</p>
<p class="ok">COPY --from=build /app/public/ public/</p>
<p class="ok">USER app</p>
</div>
</div>
<div style="flex:1; justify-content:center; gap:40px">
<div class="metric" style="--i:1"><p class="val">488 → 213 MB</p><p class="lbl">the fixture and dev-dependency layers never exist in the final image</p></div>
<div class="metric" style="--i:2"><p class="val">root → uid 10001</p><p class="lbl">and the code is owned by root, so the app can’t rewrite itself</p></div>
<div class="metric" style="--i:3"><p class="val">0 dev tools</p><p class="lbl">no Composer, PHPUnit, tests or fixtures in prod</p></div>
</div>
</div>

<!--
This is the cliff on the journey chart. The build stage keeps everything it needs to install and test — including our 250 MB fixture and PHPUnit — and none of it ships. Tests still run on every build. Note that the build stage uses the SAME base image as the runtime: that guarantees Composer resolves dependencies, and the tests run, on exactly the PHP version and extensions you ship. We also add a non-root user, and leave the code owned by root: a compromised app can’t plant a web shell in its own source. The final 213 MB is almost all FrankenPHP itself (212 MB); our app is about 1 MB.

RUN

```bash
diff -ru -x fixtures -x .env steps/6 steps/7
docker build -t demo:7 steps/7
docker image ls demo
trivy image -q --scanners vuln demo:7 | grep Total
docker run --rm demo:7 whoami                 # app
docker run --rm demo:7 ls -A /app             # public src vendor
docker run -d --rm --name web -p 8080:8080 demo:7
curl localhost:8080/                           # hello from the demo app
time docker stop -t 10 web                     # ~0.4 s
```
-->

---
class: dark between
---

<div class="head">
<p class="eyebrow fix">Scorecard</p>
<h2>Same app, same tests, very different risk</h2>
</div>
<table style="font-size:30px">
<tr><th style="width:44%"> </th><th style="width:28%">Step 1 · naive</th><th style="width:28%">Step 7 · multi-stage</th></tr>
<tr><td>.env downloadable over HTTP</td><td class="was">Yes</td><td class="now">No</td></tr>
<tr><td>Dev tools in prod</td><td class="was">Composer, PHPUnit</td><td class="now">None</td></tr>
<tr><td>Known CVEs (Trivy)</td><td class="was">2,569 · 4 critical</td><td class="now">40 · 0 critical</td></tr>
<tr><td>Runs as</td><td class="was">root</td><td class="now">app (uid 10001)</td></tr>
<tr><td>Time to docker stop</td><td class="was">10.5 s, SIGKILL</td><td class="now">0.4 s, clean</td></tr>
<tr><td>Image size</td><td class="was">880 MB</td><td class="now">213 MB</td></tr>
<tr><td>Rebuild after unrelated edit</td><td class="was">4.6 s</td><td class="now">under 1 s</td></tr>
</table>
<p class="footnote">Measured on the demo repo, Docker Desktop arm64, 3 Dec 2026. CVE counts change daily.</p>

<!--
The summary slide. Emphasise that nothing here required changing application code — it’s all in a ~20-line Dockerfile and a .dockerignore. The rows are ordered by how bad they’d be in an incident review: leaked secrets first, size last. The rebuild number for step 7 comes from the layer ordering introduced in step 4; on a real app with hundreds of Composer packages the gap is minutes.

RUN

```bash
docker image ls demo
trivy image -q --scanners vuln demo:1 | grep Total
trivy image -q --scanners vuln demo:7 | grep Total
```
-->

---
class: ''
---

<div class="head">
<p class="eyebrow fix">Take it to your next PR review</p>
<h2>Ten things to check in any PHP Dockerfile</h2>
</div>
<div class="checks">
<Check><b>.dockerignore</b>, allow-list style: no .env, auth.json, .git or local vendor/</Check>
<Check><b>Docroot is public/</b>, never the project root</Check>
<Check><b>Multi-stage:</b> Composer, dev deps, tests and fixtures never reach the final stage</Check>
<Check><b>Same base image</b> in build and runtime stages, so tests run on the PHP you ship</Check>
<Check><b>Layer order:</b> composer.json and composer.lock before source code</Check>
<Check><b>No cleanup-by-rm:</b> deleting in a later layer never shrinks the image</Check>
<Check><b>Pin the base image</b> by digest, so a rebuild can’t silently change it</Check>
<Check><b>USER</b> is non-root, and it doesn’t own the code</Check>
<Check><b>Exec form:</b> <span class="mono">CMD ["apache2-foreground"]</span>, not a shell string</Check>
<Check><b>Scan in CI:</b> <span class="mono">trivy image</span>, and fail the build on critical findings</Check>
</div>

<!--
Leave this slide up during Q&A. Each item maps to a step in the repo: 1 → step 2; 2 → step 3; 3 → step 7; 4 → step 7; 5 → step 4; 6 → step 6; 7 → not demoed (FROM image@sha256:…); 8 → step 7; 9 → step 4; 10 → step 5, where the base-image switch takes CVEs from 2,569 to 40. For hardened, shell-less PHP bases, look at Docker Hardened Images or Chainguard.
-->

---
class: dark
---

<div class="head">
<p class="eyebrow fix">Try it yourself</p>
<h2>Every step is a folder you can build and diff</h2>
</div>
<div class="cols">
<div style="flex:1.3">
<div class="code">
<p class="c"># one-time: generate the 250 MB test fixture</p>
<p>./setup.sh</p>
<p class="c"># per step: build, size, scan</p>
<p>docker build -t demo:1 steps/1</p>
<p>docker image ls demo</p>
<p>trivy image -q --scanners vuln demo:1 | grep Total</p>
<p class="c"># what changed between two steps?</p>
<p>diff -ru -x fixtures steps/2 steps/3</p>
</div>
</div>
<div style="flex:1; gap:24px">
<h3>The lesson</h3>
<p class="muted">None of these mistakes fail a build. Every fix is a line or two. The difference is <b>secrets you don’t have to rotate</b>, <b>a 4× smaller image</b>, and <b>98% fewer CVEs</b>.</p>
<p class="folder" style="margin-top:24px">steps/1 … steps/7<br>WALKTHROUGH.md</p>
</div>
</div>

<!--
Point people to the repo and WALKTHROUGH.md, which has the exact commands and expected output for each step. Requirements: Docker with BuildKit (Docker Desktop is fine) and, for the scan step, Trivy. If Docker Hub rate-limits you, docker login first.
-->
