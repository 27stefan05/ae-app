// Hell/Dunkel nach Sonnenauf- und -untergang am Kraftwerk, mit manueller Wahl
// bis zum nächsten Wechsel. Läuft im <head> vor dem ersten Zeichnen, damit die
// Seite nicht kurz hell aufblitzt. Standort aus window.aeConfig (base.html).
window.aeTheme = (function () {
    var LAT = window.aeConfig.lat;
    var LON = window.aeConfig.lon;
    var OVERRIDE = 'ae-theme-override';
    var UNTIL = 'ae-theme-override-until';

    function pad(n) { return (n < 10 ? '0' : '') + n; }

    function atHour(day, hour) {
        return new Date(day.getFullYear(), day.getMonth(), day.getDate(), hour, 0, 0, 0);
    }

    function addDays(day, days) {
        return new Date(day.getFullYear(), day.getMonth(), day.getDate() + days, day.getHours(), day.getMinutes(), day.getSeconds(), 0);
    }

    function fromLocalHours(day, hours) {
        var midnight = new Date(day.getFullYear(), day.getMonth(), day.getDate(), 0, 0, 0, 0);
        return new Date(midnight.getTime() + hours * 3600000);
    }

    function sunTimes(day) {
        if (LAT === null || LON === null) return null;
        var zenith = 90.833;
        var toRad = function (d) { return d * Math.PI / 180; };
        var toDeg = function (r) { return r * 180 / Math.PI; };
        var start = new Date(day.getFullYear(), 0, 0);
        var N = Math.floor((day - start) / 86400000);
        var tz = -day.getTimezoneOffset() / 60;
        var lngHour = LON / 15;

        function one(rising) {
            var t = N + ((rising ? 6 : 18) - lngHour) / 24;
            var M = (0.9856 * t) - 3.289;
            var L = M + (1.916 * Math.sin(toRad(M))) + (0.020 * Math.sin(toRad(2 * M))) + 282.634;
            L = (L % 360 + 360) % 360;
            var RA = toDeg(Math.atan(0.91764 * Math.tan(toRad(L))));
            RA = (RA % 360 + 360) % 360;
            var Lq = Math.floor(L / 90) * 90;
            var RAq = Math.floor(RA / 90) * 90;
            RA = (RA + (Lq - RAq)) / 15;
            var sinDec = 0.39782 * Math.sin(toRad(L));
            var cosDec = Math.cos(Math.asin(sinDec));
            var cosH = (Math.cos(toRad(zenith)) - (sinDec * Math.sin(toRad(LAT)))) / (cosDec * Math.cos(toRad(LAT)));
            if (cosH > 1 || cosH < -1) return null;
            var H = rising ? (360 - toDeg(Math.acos(cosH))) : toDeg(Math.acos(cosH));
            H = H / 15;
            var T = H + RA - (0.06571 * t) - 6.622;
            var UT = ((T - lngHour) % 24 + 24) % 24;
            return fromLocalHours(day, UT + tz);
        }

        var sunrise = one(true);
        var sunset = one(false);
        if (!sunrise || !sunset) return null;
        return { sunrise: sunrise, sunset: sunset };
    }

    function bounds(now) {
        var sun = sunTimes(now);
        if (sun && sun.sunrise < sun.sunset) {
            return { kind: 'sun', sunrise: sun.sunrise, sunset: sun.sunset };
        }
        return { kind: 'clock' };
    }

    function autoTheme(now) {
        var b = bounds(now);
        if (b.kind === 'clock') {
            var h = now.getHours();
            return (h >= 18 || h < 6) ? 'dark' : 'light';
        }
        return (now < b.sunrise || now >= b.sunset) ? 'dark' : 'light';
    }

    function nextSwitch(now) {
        var b = bounds(now);
        if (b.kind === 'clock') {
            var six = atHour(now, 6);
            var eighteen = atHour(now, 18);
            if (now < six) return six;
            if (now < eighteen) return eighteen;
            return addDays(six, 1);
        }
        if (now < b.sunrise) return b.sunrise;
        if (now < b.sunset) return b.sunset;
        var tomorrow = addDays(now, 1);
        var next = sunTimes(tomorrow);
        return next ? next.sunrise : addDays(atHour(now, 6), 1);
    }

    function clearOverride() {
        try {
            localStorage.removeItem(OVERRIDE);
            localStorage.removeItem(UNTIL);
        } catch (e) {}
    }

    function readOverride(now) {
        try {
            var theme = localStorage.getItem(OVERRIDE);
            var until = Date.parse(localStorage.getItem(UNTIL) || '');
            if ((theme === 'dark' || theme === 'light') && until && now.getTime() < until) {
                return { theme: theme, until: new Date(until) };
            }
        } catch (e) {}
        clearOverride();
        return null;
    }

    function resolve(now) {
        var over = readOverride(now);
        if (over) return { theme: over.theme, manual: true, until: over.until };
        return { theme: autoTheme(now), manual: false, until: nextSwitch(now) };
    }

    function setManual(theme, now) {
        var until = nextSwitch(now);
        try {
            localStorage.setItem(OVERRIDE, theme);
            localStorage.setItem(UNTIL, until.toISOString());
        } catch (e) {}
        return until;
    }

    function hint(state) {
        if (!state.manual) return 'automatisch';
        var when = state.until;
        return 'bis ' + pad(when.getHours()) + ':' + pad(when.getMinutes());
    }

    return {
        resolve: resolve,
        setManual: setManual,
        hint: hint,
        nextSwitch: nextSwitch,
        autoTheme: autoTheme,
        sunTimes: sunTimes
    };
})();
try {
    document.documentElement.setAttribute('data-bs-theme', window.aeTheme.resolve(new Date()).theme);
} catch (e) {
    document.documentElement.setAttribute('data-bs-theme', 'light');
}
