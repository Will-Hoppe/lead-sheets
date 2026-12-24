"""Work out which recording was asked for, then find that recording on YouTube.

Only the song and artist names are sent out: to Apple's public song catalogue
(for the official title, length and genre) and to YouTube search.
"""
import json
import re
import unicodedata
import urllib.parse
import urllib.request

from .tools import run_ytdlp

OTHER_VERSIONS = ("live", "cover", "karaoke", "remix", "acoustic", "demo", "instrumental", "lesson", "tutorial",
                  "how to play", "reaction", "sped up", "slowed", "nightcore", "8d", "432", "528 hz", "backing track",
                  "tribute", "rehearsal", "session", "concert", "reverb", "piano version", "guitar version", "edit",
                  "extended", "mashup", "drumless", "isolated", "stem", "unofficial", "from the basement", "orchestra",
                  "synthesia", "loop", "1 hour", "one hour", "fan made", "parody", "re-recorded", "bbc", "alternate", "take", "outtake",
                  "scotch mist", "remake", "teaser", "trailer", "behind the scenes")
GENRES = (("jazz", "Jazz"), ("indie", "Indie"), ("alternative", "Indie"), ("folk", "Folk"), ("singer", "Folk"),
          ("country", "Country"), ("r&b", "Soul"), ("soul", "Soul"), ("hip-hop", "Hip-Hop"), ("rap", "Hip-Hop"),
          ("classical", "Classical"), ("blues", "Blues"), ("bossa", "Bossa Nova"), ("latin", "Latin"), ("soundtrack", None),
          ("electronic", "Electronic"), ("dance", "Electronic"), ("metal", "Rock"), ("rock", "Rock"), ("pop", "Pop"))


def plain(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    text = text.replace("&", " and ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", re.sub(r"['’]", "", text)).split())


def bare_title(title):
    """A song's name without '(2015 Remaster)', '- Live', or '[Official Audio]'."""
    title = re.sub(r"\s*[\(\[][^)\]]*(remaster|version|mix|mono|stereo|feat\.?|ft\.?|official|audio|video|lyrics?|deluxe|edition|hd|4k)[^)\]]*[\)\]]", "", title or "", flags=re.I)
    return re.sub(r"\s+-\s+.*(remaster|version|mix|mono|stereo|live|single).*$", "", title, flags=re.I).strip()


def same_name(a, b):
    a, b = plain(bare_title(a)), plain(bare_title(b))
    strip = lambda s: re.sub(r"^(the|a) ", "", s)
    return bool(a) and strip(a) == strip(b)


def _catalogue(term):
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode({"term": term, "entity": "song", "limit": 50})
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "song-finder"}), timeout=20) as response:
        return json.loads(response.read(4 * 1024 * 1024))["results"]


def identify(title, artist="", *, lookup=_catalogue):
    """Official title, artist, length in seconds and an ordinary genre; None if the catalogue has no match."""
    try:
        rows = lookup(f"{artist} {title}".strip())
    except Exception:
        return None
    rows = [r for r in rows if r.get("trackTimeMillis")]
    exact = [r for r in rows if same_name(r.get("trackName", ""), title)]
    # "Weird Fishes" finds "Weird Fishes / Arpeggi", but only once no song has exactly that name.
    longer = [r for r in rows if plain(r.get("trackName", "")).startswith(plain(title) + " ")] if artist else []
    if artist:
        wanted = plain(artist)
        by_artist = lambda found: [r for r in found if wanted in plain(r.get("artistName", "")) or plain(r.get("artistName", "")) in wanted]
        matches = by_artist(exact) or by_artist(longer)
    else:
        matches = exact
    if not matches:
        return None

    def rank(row):
        text = plain(" ".join([row.get("trackName", ""), row.get("collectionName", "")]))
        asked = plain(title)
        unusual = sum(word in text and word not in asked for word in ("live", "remix", "karaoke", "tribute", "demo", "instrumental", "acoustic", "mono"))
        collected = any(word in text for word in ("greatest", "best of", "hits", "essential", "collection", "anthology", "soundtrack"))
        # The recording most albums agree on is the one people mean.
        agreeing = sum(abs(other["trackTimeMillis"] - row["trackTimeMillis"]) <= 3000 for other in matches
                       if plain(other.get("artistName", "")) == plain(row.get("artistName", "")))
        return unusual, -agreeing, collected, row.get("releaseDate", "9999")

    best = min(matches, key=rank)
    genre = plain(best.get("primaryGenreName", "")).replace("r and b", "r&b").replace("hip hop", "hip-hop")
    tag = next((name for key, name in GENRES if key in genre), None)
    return {"title": bare_title(best["trackName"]), "artist": best["artistName"], "album": best.get("collectionName", ""),
            "seconds": best["trackTimeMillis"] / 1000, "year": best.get("releaseDate", "")[:4], "tags": [tag] if tag else []}


def score_video(video, title, artist, seconds):
    """Higher is a safer match; None rules the video out. Returns (score, reasons)."""
    name, channel = plain(video.get("title")), plain(video.get("channel") or video.get("uploader"))
    duration = video.get("duration")
    if not duration or not video.get("id") or video.get("live_status") in {"is_live", "is_upcoming"}:
        return None
    asked = f" {plain(title)} {plain(artist)} "
    words = plain(bare_title(title)).split()
    if not all(f" {word} " in f" {name} " for word in words):
        return None
    who = plain(artist)
    core = re.sub(r"^the ", "", who)
    topic = channel.endswith(" topic")
    if who and core not in channel and core not in name and not topic:
        return None
    for word in OTHER_VERSIONS:
        if re.search(rf"\b{re.escape(word)}\b", name) and f" {word} " not in asked:
            return None
    points, reasons = 0, []
    if seconds:
        off = abs(duration - seconds)
        if off > max(15, .06 * seconds):
            return None
        points += 40 if off <= 2 else 30 if off <= 4 else 12 if off <= 8 else 0
        reasons.append(f"length within {off:.0f}s of the official recording")
    if topic and core in channel:
        points += 45
        reasons.append("the label's own upload")
    elif core and re.sub(r"^the | (official|music|vevo)$|vevo$", "", channel) == core:
        points += 32
        reasons.append("the artist's channel")
    elif core and core in channel:
        points += 10
    if "audio" in name.split():
        points += 12
        reasons.append("audio only")
    if "video" in name.split() and "lyric" not in name:
        points -= 8
    if video.get("channel_is_verified"):
        points += 6
    points += min(8, len(str(video.get("view_count") or "")))
    return points, reasons


def search_videos(query, count=10):
    data = json.loads(run_ytdlp(["--flat-playlist", "--dump-single-json", f"ytsearch{count}:{query}"], timeout=60))
    return data.get("entries") or []


def find_recordings(title, artist, seconds=None, *, search=search_videos):
    """Ranked candidate recordings, best first."""
    found, failure = {}, None
    for query in (f"{artist} {title} official audio", f"{artist} {title} topic", f"{artist} - {title}"):
        try:
            videos = search(query.strip())
        except Exception as error:
            failure = error
            continue
        for video in videos:
            graded = score_video(video, title, artist, seconds)
            if graded and video["id"] not in found:
                found[video["id"]] = {"id": video["id"], "url": "https://www.youtube.com/watch?v=" + video["id"],
                                      "title": video.get("title"), "channel": video.get("channel"),
                                      "seconds": video["duration"], "score": graded[0], "why": graded[1]}
        if any(v["score"] >= 90 for v in found.values()):
            break
    if not found and failure:
        raise RuntimeError(f"YouTube search failed: {failure}")
    return sorted(found.values(), key=lambda v: -v["score"])
