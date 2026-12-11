/*!
 * My IPTV — простой плагин каналов для Lampa
 * Источник каналов: M3U-плейлист по ссылке (настройки → IPTV)
 */
(function () {
    'use strict';

    if (window.my_iptv_loaded) return;
    window.my_iptv_loaded = true;

    var NAME = 'my_iptv';
    var DEFAULT_URL = 'https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8';
    var MAX_RENDER = 500; // ограничение числа карточек на экране (слабые ТВ)

    var ICON = '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M21 6h-7.59l3.29-3.29L16 2l-4 4-4-4-.71.71L10.59 6H3a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h18a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2zm0 14H3V8h18v12z"/></svg>';

    /* ---------- Локализация ---------- */
    var LANG = {
        ru: {
            title: 'IPTV', all: 'Все', fav: 'Избранное', search: 'Поиск',
            loading: 'Загрузка плейлиста…', err: 'Не удалось загрузить плейлист',
            err_fmt: 'Это не M3U-плейлист', empty: 'Каналов нет',
            retry: 'Повторить', url: 'Ссылка на плейлист (M3U)',
            url_desc: 'Ссылка обычно заканчивается на .m3u или .m3u8',
            refresh: 'Обновить', now: 'Сейчас', next: 'Далее', epg_url: 'Программа передач (JSON)',
            epg_desc: 'Необязательно. Если пусто, ссылка берётся из плейлиста',
            arch: 'Архив', arch_open: 'Архив передач', arch_hint: 'удерживайте OK', days: 'дн.',
            arch_empty: 'За этот период нет программы передач', arch_fail: 'Не удалось собрать ссылку на архив',
            today: 'Сегодня', yesterday: 'Вчера', fav_add_item: 'В избранное', fav_del_item: 'Убрать из избранного',
            fav_add: 'Добавлено в избранное', fav_del: 'Удалено из избранного',
            more: 'Показаны первые ' + MAX_RENDER + ' каналов. Выберите категорию или воспользуйтесь поиском.'
        },
        en: {
            title: 'IPTV', all: 'All', fav: 'Favorites', search: 'Search',
            loading: 'Loading playlist…', err: 'Unable to load playlist',
            err_fmt: 'Not an M3U playlist', empty: 'No channels',
            retry: 'Retry', url: 'Playlist URL (M3U)',
            url_desc: 'Usually ends with .m3u or .m3u8',
            refresh: 'Refresh', now: 'Now', next: 'Next', epg_url: 'TV guide (JSON)',
            epg_desc: 'Optional. If empty, the link is taken from the playlist',
            arch: 'Archive', arch_open: 'Catch-up TV', arch_hint: 'hold OK', days: 'd',
            arch_empty: 'No programme data for this period', arch_fail: 'Could not build the archive link',
            today: 'Today', yesterday: 'Yesterday', fav_add_item: 'Add to favorites', fav_del_item: 'Remove from favorites',
            fav_add: 'Added to favorites', fav_del: 'Removed from favorites',
            more: 'First ' + MAX_RENDER + ' channels shown. Pick a category or use search.'
        }
    };

    function t(key) {
        var lang = Lampa.Storage.get('language', 'ru');
        return (LANG[lang] || LANG.ru)[key] || LANG.en[key] || key;
    }

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    /* ---------- Разбор M3U ---------- */
    function parseM3U(text) {
        text = String(text || '').replace(/^\uFEFF/, '');
        if (!/^\s*#EXTM3U/i.test(text.slice(0, 64))) return null;

        var lines = text.split(/\r?\n/);
        var epgMatch = lines[0].match(/x-epg-json="([^"]*)"/i);
        var g = {}, gre = /([\w-]+)="([^"]*)"/g, gm;
        while ((gm = gre.exec(lines[0]))) g[gm[1].toLowerCase()] = gm[2];
        var channels = [];
        var cur = null;
        var extGroup = '';

        for (var i = 1; i < lines.length; i++) {
            var line = lines[i].trim();
            if (!line) continue;

            var m;
            if ((m = line.match(/^#EXTGRP:\s*(.+)$/i))) {
                extGroup = m[1].trim();
            } else if (/^#EXTINF:/i.test(line)) {
                var attrs = {};
                var re = /([\w-]+)="([^"]*)"/g, a;
                while ((a = re.exec(line))) attrs[a[1].toLowerCase()] = a[2];
                var comma = line.lastIndexOf(',');
                cur = {
                    name: comma >= 0 ? line.substring(comma + 1).trim() : '',
                    logo: attrs['tvg-logo'] || '',
                    tvg: attrs['tvg-id'] || attrs['tvg-name'] || '',
                    arch: archiveOf(attrs, g),
                    group: attrs['group-title'] || extGroup || ''
                };
            } else if (line.charAt(0) !== '#' && /^https?:\/\//i.test(line)) {
                var c = cur || { name: '', logo: '', tvg: '', arch: null, group: extGroup };
                cur = null;
                channels.push({
                    id: channels.length,
                    name: c.name || ('Ch ' + (channels.length + 1)),
                    logo: c.logo,
                    tvg: c.tvg || c.name,
                    arch: c.arch,
                    group: c.group || 'Other',
                    url: line
                });
            }
        }
        channels.epgUrl = epgMatch ? epgMatch[1] : '';
        return channels;
    }

    /* ---------- Загрузка с кешем ---------- */
    var cache = { url: '', channels: null };

    function loadPlaylist(url, ok, fail, force) {
        if (!force && cache.url === url && cache.channels && Date.now() - cache.time < TTL) return ok(cache.channels);

        var finish = function (text) {
            var list = parseM3U(text);
            if (list === null) return fail('format');
            if (!list.length) return fail('empty');
            cache = { url: url, channels: list, time: Date.now() };
            ok(list);
        };

        var req = new Lampa.Reguest();
        req.timeout(20000);
        req.native(bust(url), function (data) {
            finish(typeof data === 'string' ? data : '');
        }, function () {
            fail('network');
        }, false, { dataType: 'text' });
    }

    /* ---------- Программа передач ---------- */
    var epg = { url: '', data: null };

    var TTL = 10 * 60 * 1000;   // сколько держим скачанные плейлист и программу в памяти

    // У GitHub (raw и Pages) файлы кешируются на несколько минут. Для его адресов добавляем
    // параметр, чтобы после обновления файла сразу получать новую версию. Остальные ссылки не трогаем.
    function bust(url) {
        if (!/^https:\/\/(raw\.githubusercontent\.com|[\w-]+\.github\.io)\//i.test(url)) return url;
        return url + (url.indexOf('?') < 0 ? '?' : '&') + '_=' + Date.now();
    }

    function loadEpg(url, done, force) {
        if (!url) return done();
        if (!force && epg.url === url && epg.data && Date.now() - epg.time < TTL) return done();
        var req = new Lampa.Reguest();
        req.timeout(30000);
        req.native(bust(url), function (data) {
            try {
                var j = typeof data === 'string' ? JSON.parse(data) : data;
                if (j && j.ch) epg = { url: url, data: j.ch, time: Date.now() };
            } catch (e) { /* битый файл: работаем без программы */ }
            done();
        }, function () { done(); }, false, { dataType: 'text' });
    }

    // формат: epg.ch[tvg-id] = [[начало, конец, название, описание], ...], время в секундах UTC
    function nowNext(tvg) {
        var list = epg.data && tvg && epg.data[tvg];
        if (!list) return null;
        var n = Math.floor(Date.now() / 1000);
        for (var i = 0; i < list.length; i++) {
            if (list[i][0] <= n && n < list[i][1]) return { cur: list[i], next: list[i + 1] || null };
        }
        return null;
    }

    function hm(sec) {
        var d = new Date(sec * 1000);
        return ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2);
    }

    function progress(p) {
        var v = (Date.now() / 1000 - p[0]) / (p[1] - p[0]) * 100;
        return Math.max(0, Math.min(100, Math.round(v)));
    }

    /* ---------- Архив (catchup) ---------- */
    function p2(n) { return ('0' + n).slice(-2); }

    function dm(sec) {
        var d = new Date(sec * 1000);
        return p2(d.getDate()) + '.' + p2(d.getMonth() + 1);
    }

    function dayLabel(sec) {
        var key = function (x) { return x.getFullYear() * 10000 + x.getMonth() * 100 + x.getDate(); };
        var d = new Date(sec * 1000), n = new Date();
        if (key(d) === key(n)) return t('today');
        if (key(d) === key(new Date(n.getTime() - 86400000))) return t('yesterday');
        return dm(sec);
    }

    function fmtUtc(sec, f) {
        var d = new Date(sec * 1000);
        var m = { Y: d.getUTCFullYear(), m: p2(d.getUTCMonth() + 1), d: p2(d.getUTCDate()),
                  H: p2(d.getUTCHours()), M: p2(d.getUTCMinutes()), S: p2(d.getUTCSeconds()) };
        return f.replace(/[YmdHMS]/g, function (c) { return m[c]; });
    }

    // Атрибуты канала (с наследованием от шапки #EXTM3U) -> настройки архива или null
    function archiveOf(a, g) {
        var type = a['catchup'] || (a['catchup-source'] ? 'default' : '') ||
                   g['catchup'] || (g['catchup-source'] ? 'default' : '');
        type = String(type).toLowerCase();
        if (!type || type === 'disabled' || type === 'none') return null;
        if (type === 'timeshift') type = 'shift';
        if (type.indexOf('flussonic') === 0 || type === 'fs') type = 'flussonic';
        // сначала настройки самого канала, потом шапка плейлиста, иначе 3 дня
        var d = a['catchup-days'] || a['timeshift'] || a['tvg-rec'];
        var h = a['catchup-hours'];
        var days = d !== undefined && d !== '' ? parseFloat(d)
            : h ? parseFloat(h) / 24
            : g['catchup-days'] ? parseFloat(g['catchup-days']) : 3;
        if (!(days > 0)) return null;
        return { type: type, source: a['catchup-source'] || g['catchup-source'] || '', days: days };
    }

    // Ссылка на передачу в архиве. start/end: unix-время, секунды
    function archiveUrl(ch, start, end) {
        var a = ch.arch, url = ch.url;
        if (!a) return '';
        var now = Math.floor(Date.now() / 1000);
        var dur = Math.max(1, end - start);
        var timeKeys = { utc: start, start: start, utcend: end, end: end, lutc: now, now: now, timestamp: now };

        function fill(tpl) {
            return tpl.replace(/\$?\{(\w+)(?::([^}]*))?\}/g, function (all, key, f) {
                if (/^[YmdHMS]$/.test(key)) return fmtUtc(start, key);
                if (timeKeys.hasOwnProperty(key)) return f ? fmtUtc(timeKeys[key], f) : timeKeys[key];
                if (key === 'duration') return dur;
                if (key === 'offset') return now - start;
                return all;
            });
        }

        switch (a.type) {
            case 'default':
                return a.source ? fill(a.source) : '';
            case 'append':
                return a.source ? url + fill(a.source) : '';
            case 'shift':
                return url + (url.indexOf('?') < 0 ? '?' : '&') + 'utc=' + start + '&lutc=' + now;
            case 'flussonic':
                if (/\/(index|video|mono)\.m3u8/.test(url))
                    return url.replace(/\/(index|video|mono)\.m3u8/, '/$1-' + start + '-' + dur + '.m3u8');
                if (/\/mpegts/.test(url)) return url.replace(/\/mpegts/, '/timeshift_abs-' + start + '.ts');
                return '';
            case 'xc':
                var m = url.match(/^(https?:\/\/[^\/]+)\/(?:live\/)?([^\/]+)\/([^\/]+)\/([^\/.?]+)(\.\w+)?(\?.*)?$/);
                return m ? m[1] + '/timeshift/' + m[2] + '/' + m[3] + '/' + Math.ceil(dur / 60) + '/' +
                    fmtUtc(start, 'Y-m-d:H-M') + '/' + m[4] + (m[5] || '.ts') : '';
        }
        return a.source ? fill(a.source) : '';
    }

    // Уже начавшиеся передачи за последние days суток, новые первыми
    function pastPrograms(tvg, days) {
        var list = epg.data && tvg && epg.data[tvg];
        if (!list) return [];
        var n = Math.floor(Date.now() / 1000), from = n - days * 86400;
        return list.filter(function (p) { return p[0] < n && p[0] >= from - 60; }).reverse();
    }

    /* ---------- Избранное ---------- */
    function favKey(ch) { return ch.name + '|' + ch.url; }

    function getFav() {
        var f = Lampa.Storage.get(NAME + '_fav', '[]');
        return Array.isArray(f) ? f : [];
    }

    function toggleFav(ch) {
        var f = getFav(), k = favKey(ch), i = f.indexOf(k);
        if (i >= 0) f.splice(i, 1); else f.push(k);
        Lampa.Storage.set(NAME + '_fav', f);
        return i < 0;
    }

    /* ---------- Стили ---------- */
    function addStyles() {
        if ($('#' + NAME + '-style').length) return;
        $('head').append('<style id="' + NAME + '-style">' +
            '.iptv-wrap{padding:1em 1.5em}' +
            '.iptv-chips{display:flex;flex-wrap:wrap;margin-bottom:1em}' +
            '.iptv-chip{padding:.5em 1em;margin:0 .5em .5em 0;border-radius:2em;background:rgba(255,255,255,.08);font-size:1.1em}' +
            '.iptv-chip.active{background:rgba(255,255,255,.25)}' +
            '.iptv-chip.focus{background:#fff;color:#000}' +
            '.iptv-grid{display:flex;flex-wrap:wrap}' +
            '.iptv-card{width:12.5em;margin:0 1em 1em 0;border-radius:.6em;background:rgba(255,255,255,.06);overflow:hidden}' +
            '.iptv-card.focus{background:#fff;color:#000}' +
            '.iptv-card__logo{height:6.5em;display:flex;align-items:center;justify-content:center;padding:.6em;position:relative}' +
            '.iptv-card__logo img{max-width:100%;max-height:100%;object-fit:contain}' +
            '.iptv-card__stub{font-size:2em;opacity:.5;position:absolute}' +
            '.iptv-card__name{padding:.5em .7em;font-size:1em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}' +
            '.iptv-card__star{position:absolute;top:.3em;right:.5em;color:#ffc107}' +
            '.iptv-msg{padding:2em;text-align:center;font-size:1.3em;opacity:.8}' +
            '.iptv-hint{padding:.5em 0 1em;opacity:.6}' +
            '.iptv-info{min-height:5.6em;margin-bottom:.8em;line-height:1.35}' +
            '.iptv-info b{font-size:1.2em}.iptv-info .dim{opacity:.6}' +
            '.iptv-card__now{padding:0 .7em .4em;font-size:.85em;opacity:.7;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}' +
            '.iptv-card__arch{position:absolute;top:.3em;left:.4em;font-size:.65em;padding:.1em .45em;border-radius:.3em;background:rgba(76,175,80,.85);color:#fff}' +
            '.iptv-card__bar{height:.25em;background:rgba(128,128,128,.3);margin:0 .7em .6em}' +
            '.iptv-card__bar i{display:block;height:100%;background:#4caf50}' +
            '</style>');
    }

    /* ---------- Компонент ---------- */
    function Component(object) {
        var scroll = new Lampa.Scroll({ mask: true, over: true, step: 250 });
        var html = $('<div></div>');
        var body = $('<div class="iptv-wrap"></div>');
        var channels = [];
        var state = { group: '', query: '' };
        var last = null;
        var self = this;
        var info = $();

        function showInfo(ch) {
            if (!ch) return info.html('');
            var np = nowNext(ch.tvg);
            var h = '<b>' + esc(ch.name) + '</b>';
            if (np) {
                h += '<br>' + esc(t('now')) + ': ' + hm(np.cur[0]) + '–' + hm(np.cur[1]) + ' ' + esc(np.cur[2]);
                if (np.next) h += '<br><span class="dim">' + esc(t('next')) + ': ' + hm(np.next[0]) + ' ' + esc(np.next[2]) + '</span>';
                else if (np.cur[3]) h += '<br><span class="dim">' + esc(np.cur[3].substr(0, 160)) + '</span>';
            }
            if (ch.arch) h += '<br><span class="dim">' + esc(t('arch')) + ': ' + Math.round(ch.arch.days) + ' ' +
                esc(t('days')) + ' · ' + esc(t('arch_hint')) + '</span>';
            info.html(h);
        }

        function favToggle(ch) {
            Lampa.Noty.show(toggleFav(ch) ? t('fav_add') : t('fav_del'));
            draw(false);
        }

        function openArchive(ch) {
            var list = pastPrograms(ch.tvg, ch.arch.days);
            if (!list.length) return Lampa.Noty.show(t('arch_empty'));
            var nowSec = Math.floor(Date.now() / 1000), items = [], day = '';
            list.slice(0, 300).forEach(function (p) {
                var label = dayLabel(p[0]);
                if (label !== day) { day = label; items.push({ title: label, separator: true }); }
                items.push({
                    title: hm(p[0]) + '  ' + p[2] + (p[1] > nowSec ? '  (' + t('now') + ')' : ''),
                    subtitle: p[3] ? p[3].substr(0, 90) : '',
                    value: p
                });
            });
            Lampa.Select.show({
                title: ch.name + ' · ' + t('arch'),
                items: items,
                onSelect: function (a) {
                    var p = a.value, url = archiveUrl(ch, p[0], p[1]);
                    if (!url) return Lampa.Noty.show(t('arch_fail'));
                    Lampa.Player.play({ title: ch.name + ' — ' + p[2], url: url });
                    Lampa.Player.playlist([]);
                },
                onBack: function () { Lampa.Controller.toggle(NAME); }
            });
        }

        function groupList() {
            var seen = {}, out = [];
            channels.forEach(function (c) {
                if (!seen[c.group]) { seen[c.group] = 1; out.push(c.group); }
            });
            return out;
        }

        function filtered() {
            var fav = getFav();
            var q = state.query.toLowerCase();
            return channels.filter(function (c) {
                if (state.group === '__fav') { if (fav.indexOf(favKey(c)) < 0) return false; }
                else if (state.group && c.group !== state.group) return false;
                if (q && c.name.toLowerCase().indexOf(q) < 0) return false;
                return true;
            });
        }

        function play(ch, list) {
            var playlist = list.map(function (c) {
                return { title: c.name, url: c.url, iptv: true, tv: true };
            });
            Lampa.Player.play({ title: ch.name, url: ch.url, iptv: true, tv: true });
            Lampa.Player.playlist(playlist);
        }

        function makeChip(label, group, active) {
            var el = $('<div class="selector iptv-chip' + (active ? ' active' : '') + '">' + esc(label) + '</div>');
            el.on('hover:focus', function () { showInfo(null); });
            el.on('hover:enter', function () {
                state.group = group;
                state.query = '';
                draw(true);
            });
            el.on('hover:focus', function (e) { last = e.target; scroll.update($(e.target), true); });
            return el;
        }

        function makeCard(ch, list, fav) {
            var initials = esc(ch.name.replace(/[^A-Za-zА-Яа-я0-9]/g, '').substr(0, 2).toUpperCase() || '?');
            var star = fav.indexOf(favKey(ch)) >= 0 ? '<span class="iptv-card__star">★</span>' : '';
            var badge = ch.arch ? '<span class="iptv-card__arch">' + esc(t('arch')) + '</span>' : '';
            var np = nowNext(ch.tvg);
            var epgHtml = np ? '<div class="iptv-card__now">' + esc(np.cur[2]) + '</div>' +
                '<div class="iptv-card__bar"><i style="width:' + progress(np.cur) + '%"></i></div>' : '';
            var el = $(
                '<div class="selector iptv-card">' +
                '<div class="iptv-card__logo"><span class="iptv-card__stub">' + initials + '</span>' +
                (ch.logo ? '<img src="' + esc(ch.logo) + '" alt="">' : '') + star + badge + '</div>' +
                '<div class="iptv-card__name">' + esc(ch.name) + '</div>' + epgHtml + '</div>'
            );
            el.find('img').on('error', function () { $(this).remove(); });
            el.on('hover:enter', function () { play(ch, list); });
            el.on('hover:focus', function () { showInfo(ch); });
            el.on('hover:long', function () {
                if (!ch.arch) return favToggle(ch);
                Lampa.Select.show({
                    title: ch.name,
                    items: [
                        { title: t('arch_open'), subtitle: Math.round(ch.arch.days) + ' ' + t('days'), value: 'arch' },
                        { title: getFav().indexOf(favKey(ch)) >= 0 ? t('fav_del_item') : t('fav_add_item'), value: 'fav' }
                    ],
                    onSelect: function (a) { if (a.value === 'fav') favToggle(ch); else openArchive(ch); },
                    onBack: function () { Lampa.Controller.toggle(NAME); }
                });
            });
            el.on('hover:focus', function (e) { last = e.target; scroll.update($(e.target), true); });
            return el;
        }

        function draw(focusFirstCard) {
            var idx = last ? body.find('.selector').index(last) : -1;
            body.empty();
            info = $('<div class="iptv-info"></div>');
            body.append(info);

            var fav = getFav();
            var chips = $('<div class="iptv-chips"></div>');

            var searchChip = $('<div class="selector iptv-chip">🔍 ' + esc(t('search')) +
                (state.query ? ': ' + esc(state.query) : '') + '</div>');
            searchChip.on('hover:enter', function () {
                Lampa.Input.edit({ free: true, title: t('search'), nosave: true, value: state.query }, function (val) {
                    state.query = (val || '').trim();
                    if (state.query) state.group = '';
                    draw(true);
                    Lampa.Controller.toggle(NAME);
                });
            });
            searchChip.on('hover:focus', function (e) { last = e.target; scroll.update($(e.target), true); });
            chips.append(searchChip);

            var refreshChip = $('<div class="selector iptv-chip">↻ ' + esc(t('refresh')) + '</div>');
            refreshChip.on('hover:enter', function () { self.load(true); });
            refreshChip.on('hover:focus', function (e) { last = e.target; scroll.update($(e.target), true); showInfo(null); });
            chips.append(refreshChip);

            if (fav.length) chips.append(makeChip('★ ' + t('fav'), '__fav', state.group === '__fav'));
            chips.append(makeChip(t('all'), '', state.group === ''));
            groupList().forEach(function (g) { chips.append(makeChip(g, g, state.group === g)); });
            body.append(chips);

            var list = filtered();
            if (!list.length) {
                body.append('<div class="iptv-msg">' + esc(t('empty')) + '</div>');
            } else {
                if (list.length > MAX_RENDER) body.append('<div class="iptv-hint">' + esc(t('more')) + '</div>');
                var grid = $('<div class="iptv-grid"></div>');
                list.slice(0, MAX_RENDER).forEach(function (ch) { grid.append(makeCard(ch, list, fav)); });
                body.append(grid);
            }

            var firstCard = body.find('.iptv-card').eq(0);
            if (focusFirstCard && firstCard.length) last = firstCard[0];
            else last = idx >= 0 ? body.find('.selector').eq(idx)[0] : null;
            if (self.started) {
                Lampa.Controller.collectionSet(scroll.render());
                Lampa.Controller.collectionFocus(last || false, scroll.render());
            }
        }

        function showMessage(text, retry) {
            body.empty().append('<div class="iptv-msg">' + esc(text) + '</div>');
            if (retry) {
                var btn = $('<div class="selector iptv-chip" style="display:inline-block">' + esc(t('retry')) + '</div>');
                btn.on('hover:enter', function () { self.load(true); });
                btn.on('hover:focus', function (e) { last = e.target; });
                body.append($('<div style="text-align:center"></div>').append(btn));
            }
            if (self.started) {
                Lampa.Controller.collectionSet(scroll.render());
                Lampa.Controller.collectionFocus(false, scroll.render());
            }
        }

        this.load = function (force) {
            var url = Lampa.Storage.field(NAME + '_url') || DEFAULT_URL;
            showMessage(t('loading'));
            loadPlaylist(url, function (list) {
                channels = list;
                draw(true);
                loadEpg(Lampa.Storage.field(NAME + '_epg') || list.epgUrl, function () {
                    if (!self.destroyed && epg.data) draw(false);
                }, force);
            }, function (reason) {
                showMessage(reason === 'format' ? t('err_fmt') : reason === 'empty' ? t('empty') : t('err'), true);
            }, force);
        };

        this.create = function () {
            addStyles();
            scroll.minus();
            html.append(scroll.render());
            scroll.append(body);
            this.load(false);
            return this.render();
        };

        this.render = function () { return html; };

        this.start = function () {
            self.started = true;
            Lampa.Controller.add(NAME, {
                toggle: function () {
                    Lampa.Controller.collectionSet(scroll.render());
                    Lampa.Controller.collectionFocus(last || false, scroll.render());
                },
                up: function () {
                    if (Navigator.canmove('up')) Navigator.move('up');
                    else Lampa.Controller.toggle('head');
                },
                down: function () { if (Navigator.canmove('down')) Navigator.move('down'); },
                left: function () {
                    if (Navigator.canmove('left')) Navigator.move('left');
                    else Lampa.Controller.toggle('menu');
                },
                right: function () { if (Navigator.canmove('right')) Navigator.move('right'); },
                back: function () { Lampa.Activity.backward(); }
            });
            Lampa.Controller.toggle(NAME);
        };

        this.pause = function () {};
        this.stop = function () {};

        this.destroy = function () {
            self.started = false;
            self.destroyed = true;
            scroll.destroy();
            html.remove();
            body.remove();
            channels = [];
        };
    }

    /* ---------- Инициализация ---------- */
    function init() {
        Lampa.Component.add(NAME, Component);

        Lampa.SettingsApi.addComponent({ component: NAME, name: t('title'), icon: ICON });
        Lampa.SettingsApi.addParam({
            component: NAME,
            param: { name: NAME + '_url', type: 'input', values: '', placeholder: 'http://example.com/list.m3u8', default: DEFAULT_URL },
            field: { name: t('url'), description: t('url_desc') },
            onChange: function () { cache = { url: '', channels: null }; }
        });
        Lampa.SettingsApi.addParam({
            component: NAME,
            param: { name: NAME + '_epg', type: 'input', values: '', placeholder: 'https://.../epg.json', default: '' },
            field: { name: t('epg_url'), description: t('epg_desc') },
            onChange: function () { epg = { url: '', data: null }; }
        });

        var item = $('<li class="menu__item selector"><div class="menu__ico">' + ICON +
            '</div><div class="menu__text">' + esc(t('title')) + '</div></li>');
        item.on('hover:enter', function () {
            Lampa.Activity.push({ url: '', title: t('title'), component: NAME, page: 1 });
        });
        $('.menu .menu__list').eq(0).append(item);
    }

    if (window.appready) init();
    else Lampa.Listener.follow('app', function (e) { if (e.type === 'ready') init(); });
})();
