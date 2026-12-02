"""
Shared location canonicalization + region classification. Single source of
truth used by both the live ingestion path (fetch_postings.py, as postings
are fetched) and the one-time normalize_locations backfill -- so
normalization done today doesn't decay the next time the scrapers run.

Region is a coarse bucket (us / europe / other / remote / unknown) for
company-level flagging ("do they have US or Europe postings"), independent
of the fine-grained Location.city value used for display. A raw string can
canonicalize to a specific city AND resolve to a region even when the two
disagree in specificity (e.g. "Remote" -> region="remote", city=None).

Strings with no recognizable place resolve to region "other" / country
"Other" (2026-11-30: no more manual-review queue); only an empty string is
left unconfident. Strings that list several places ("SF, CA | NYC, NY",
"Remote (United States | Canada)") are split by split_location_string() /
expand_location_dict() into one Location each -- a posting can link to many.
Matching runs on an accent-folded copy, so "Montréal" == "Montreal".
"""

import re
import unicodedata
from dataclasses import dataclass


def fold(text: str) -> str:
    """Strip accents for matching ("Düsseldorf" -> "Dusseldorf")."""
    text = text.replace("ß", "ss")
    return "".join(
        c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)
    )


US_STATES = {
    "alabama": "AL",
    "alaska": "AK",
    "arizona": "AZ",
    "arkansas": "AR",
    "california": "CA",
    "colorado": "CO",
    "connecticut": "CT",
    "delaware": "DE",
    "florida": "FL",
    "georgia": "GA",
    "hawaii": "HI",
    "idaho": "ID",
    "illinois": "IL",
    "indiana": "IN",
    "iowa": "IA",
    "kansas": "KS",
    "kentucky": "KY",
    "louisiana": "LA",
    "maine": "ME",
    "maryland": "MD",
    "massachusetts": "MA",
    "michigan": "MI",
    "minnesota": "MN",
    "mississippi": "MS",
    "missouri": "MO",
    "montana": "MT",
    "nebraska": "NE",
    "nevada": "NV",
    "new hampshire": "NH",
    "new jersey": "NJ",
    "new mexico": "NM",
    "new york": "NY",
    "north carolina": "NC",
    "north dakota": "ND",
    "ohio": "OH",
    "oklahoma": "OK",
    "oregon": "OR",
    "pennsylvania": "PA",
    "rhode island": "RI",
    "south carolina": "SC",
    "south dakota": "SD",
    "tennessee": "TN",
    "texas": "TX",
    "utah": "UT",
    "vermont": "VT",
    "virginia": "VA",
    "washington": "WA",
    "west virginia": "WV",
    "wisconsin": "WI",
    "wyoming": "WY",
    "district of columbia": "DC",
}
STATE_ABBRS = sorted(set(US_STATES.values()))
STATE_ABBR_RE = re.compile(r",\s*(" + "|".join(STATE_ABBRS) + r")\b(?!\.)")
STATE_NAME_RE = re.compile(
    r"\b(" + "|".join(re.escape(n) for n in US_STATES) + r")\b", re.IGNORECASE
)
# No trailing \b after the optional dot: \b requires a word/non-word
# transition, but a literal "." is itself non-word, so "\b" fails right
# after it whenever followed by another non-word char (space, end-of-string)
# -- "U.S." at the end of "Remote U.S." would never match with a trailing \b.
# The negative lookahead alone already prevents matching into a longer word.
US_COUNTRY_RE = re.compile(r"\bunited states\b|\bu\.s\.a?\.?(?!\w)", re.IGNORECASE)
# Bare "US"/"USA" (no periods) -- extremely common as a standalone location
# value ("US", "US Remote", "USA - Remote") and missed by US_COUNTRY_RE above,
# which requires the dotted form. Case-sensitive on purpose: an
# IGNORECASE \bus\b would match the pronoun "us" in ordinary text, which
# US_COUNTRY_RE's dotted form doesn't risk. Location strings that spell it
# lowercase are rare enough to fall through to REMOTE_US_RE or manual review.
US_BARE_ABBR_RE = re.compile(r"\bUSA?\b")
REMOTE_US_RE = re.compile(r"remote.{0,20}\b(us|usa|u\.s\.)\b", re.IGNORECASE)
BARE_REMOTE_RE = re.compile(r"^\s*remote(\s*,\s*remote)*\s*$", re.IGNORECASE)
# Bare workplace-type descriptors carry zero geographic signal -- treat like
# BARE_REMOTE (auto-accept as region "unknown", not "confusing": a human
# reviewing "Hybrid" alone has nothing more to go on either).
BARE_WORKPLACE_TYPE_RE = re.compile(
    r"^\s*(hybrid|on-?site|in-?office|remote)\s*$", re.IGNORECASE
)
# Bare continent/multi-country region words. EMEA/APAC/LATAM span more than
# one of our buckets (EMEA includes the Middle East and Africa, not just
# Europe) so they resolve to "other", not "europe" -- mapping EMEA to Europe
# would be a real misclassification, not just an imprecise one.
OTHER_REGION_WORD_RE = re.compile(
    r"\b(emea|apac|latam|north america|latin america|\basia\b)\b", re.IGNORECASE
)
GLOBAL_REMOTE_RE = re.compile(
    r"\b(global|anywhere|world.?wide|remoto)\b", re.IGNORECASE
)
EUROPE_REGION_WORD_RE = re.compile(r"\b(europe|european union)\b", re.IGNORECASE)
# Unambiguous-in-context US-only phrase with no single city/state token to
# match against -- "Bay Area" always means the SF Bay Area on a US tech
# company's job board.
US_REGION_PHRASE_RE = re.compile(r"\bbay area\b", re.IGNORECASE)

# City -> canonical display name + state. Deliberately excludes names
# ambiguous with a well-known foreign city (Cambridge/Portland/Birmingham UK)
# since there's no country context in a bare city string to disambiguate.
US_CITIES = {
    "san francisco": ("San Francisco", "CA"),
    "sf": ("San Francisco", "CA"),
    "south san francisco": ("South San Francisco", "CA"),
    "palo alto": ("Palo Alto", "CA"),
    "mountain view": ("Mountain View", "CA"),
    "sunnyvale": ("Sunnyvale", "CA"),
    "cupertino": ("Cupertino", "CA"),
    "menlo park": ("Menlo Park", "CA"),
    "redwood city": ("Redwood City", "CA"),
    "san mateo": ("San Mateo", "CA"),
    "santa clara": ("Santa Clara", "CA"),
    "fremont": ("Fremont", "CA"),
    "berkeley": ("Berkeley", "CA"),
    "oakland": ("Oakland", "CA"),
    "emeryville": ("Emeryville", "CA"),
    "burlingame": ("Burlingame", "CA"),
    "san jose": ("San Jose", "CA"),
    "los angeles": ("Los Angeles", "CA"),
    "san diego": ("San Diego", "CA"),
    "sacramento": ("Sacramento", "CA"),
    "irvine": ("Irvine", "CA"),
    "pasadena": ("Pasadena", "CA"),
    "santa monica": ("Santa Monica", "CA"),
    "santa barbara": ("Santa Barbara", "CA"),
    "seattle": ("Seattle", "WA"),
    "bellevue": ("Bellevue", "WA"),
    "chicago": ("Chicago", "IL"),
    "boston": ("Boston", "MA"),
    "somerville": ("Somerville", "MA"),
    "austin": ("Austin", "TX"),
    "dallas": ("Dallas", "TX"),
    "houston": ("Houston", "TX"),
    "san antonio": ("San Antonio", "TX"),
    "plano": ("Plano", "TX"),
    "denver": ("Denver", "CO"),
    "boulder": ("Boulder", "CO"),
    "atlanta": ("Atlanta", "GA"),
    "miami": ("Miami", "FL"),
    "orlando": ("Orlando", "FL"),
    "tampa": ("Tampa", "FL"),
    "nashville": ("Nashville", "TN"),
    "phoenix": ("Phoenix", "AZ"),
    "scottsdale": ("Scottsdale", "AZ"),
    "philadelphia": ("Philadelphia", "PA"),
    "pittsburgh": ("Pittsburgh", "PA"),
    "detroit": ("Detroit", "MI"),
    "ann arbor": ("Ann Arbor", "MI"),
    "minneapolis": ("Minneapolis", "MN"),
    "st. louis": ("St. Louis", "MO"),
    "saint louis": ("St. Louis", "MO"),
    "kansas city": ("Kansas City", "MO"),
    "cincinnati": ("Cincinnati", "OH"),
    "columbus": ("Columbus", "OH"),
    "cleveland": ("Cleveland", "OH"),
    "milwaukee": ("Milwaukee", "WI"),
    "las vegas": ("Las Vegas", "NV"),
    "salt lake city": ("Salt Lake City", "UT"),
    "charlotte": ("Charlotte", "NC"),
    "raleigh": ("Raleigh", "NC"),
    "durham": ("Durham", "NC"),
    "new orleans": ("New Orleans", "LA"),
    "baltimore": ("Baltimore", "MD"),
    "brooklyn": ("Brooklyn", "NY"),
    "manhattan": ("Manhattan", "NY"),
    "bronx": ("Bronx", "NY"),
    "queens": ("Queens", "NY"),
    "staten island": ("Staten Island", "NY"),
    "nyc": ("New York City", "NY"),
    "new york city": ("New York City", "NY"),
    "new york": ("New York City", "NY"),
    "washington dc": ("Washington", "DC"),
    "washington, d.c.": ("Washington", "DC"),
    "arlington": ("Arlington", "VA"),
    "reston": ("Reston", "VA"),
    "jersey city": ("Jersey City", "NJ"),
    "hoboken": ("Hoboken", "NJ"),
    "providence": ("Providence", "RI"),
    "portland, or": ("Portland", "OR"),
    "cambridge, ma": ("Cambridge", "MA"),
    "albuquerque": ("Albuquerque", "NM"),
    "santa fe": ("Santa Fe", "NM"),
    "tucson": ("Tucson", "AZ"),
    "tempe": ("Tempe", "AZ"),
    "el paso": ("El Paso", "TX"),
    "fort worth": ("Fort Worth", "TX"),
    "indianapolis": ("Indianapolis", "IN"),
    "louisville": ("Louisville", "KY"),
    "memphis": ("Memphis", "TN"),
    "oklahoma city": ("Oklahoma City", "OK"),
    "omaha": ("Omaha", "NE"),
    "des moines": ("Des Moines", "IA"),
    "boise": ("Boise", "ID"),
    "spokane": ("Spokane", "WA"),
    "tacoma": ("Tacoma", "WA"),
    "redmond": ("Redmond", "WA"),
    "kirkland": ("Kirkland", "WA"),
    "reno": ("Reno", "NV"),
    "honolulu": ("Honolulu", "HI"),
    "anchorage": ("Anchorage", "AK"),
    "jacksonville": ("Jacksonville", "FL"),
    "fort lauderdale": ("Fort Lauderdale", "FL"),
    "buffalo": ("Buffalo", "NY"),
    "hartford": ("Hartford", "CT"),
    "new haven": ("New Haven", "CT"),
    "huntsville": ("Huntsville", "AL"),
    "san bernardino": ("San Bernardino", "CA"),
    "long beach": ("Long Beach", "CA"),
    "el segundo": ("El Segundo", "CA"),
    "culver city": ("Culver City", "CA"),
}
MAJOR_CITY_RE = re.compile(
    r"\b("
    + "|".join(re.escape(c) for c in sorted(US_CITIES, key=len, reverse=True))
    + r")\b",
    re.IGNORECASE,
)

EUROPE_COUNTRIES = {
    # "wales" deliberately excluded -- collides with "New South Wales"
    # (Australia); "england"/"scotland"/"united kingdom"/"uk" cover the UK
    # signal without that collision risk.
    "united kingdom": "UK",
    "uk": "UK",
    "england": "UK",
    "scotland": "UK",
    "ireland": "Ireland",
    "germany": "Germany",
    "france": "France",
    "spain": "Spain",
    "portugal": "Portugal",
    "italy": "Italy",
    "netherlands": "Netherlands",
    "belgium": "Belgium",
    "switzerland": "Switzerland",
    "austria": "Austria",
    "sweden": "Sweden",
    "norway": "Norway",
    "denmark": "Denmark",
    "finland": "Finland",
    "poland": "Poland",
    "czech republic": "Czech Republic",
    "czechia": "Czech Republic",
    "romania": "Romania",
    "greece": "Greece",
    "hungary": "Hungary",
    "serbia": "Serbia",
    "croatia": "Croatia",
    "bulgaria": "Bulgaria",
    "slovakia": "Slovakia",
    "estonia": "Estonia",
    "latvia": "Latvia",
    "lithuania": "Lithuania",
    "ukraine": "Ukraine",
    "iceland": "Iceland",
    "luxembourg": "Luxembourg",
    "malta": "Malta",
    "slovenia": "Slovenia",
    "cyprus": "Cyprus",
    "albania": "Albania",
    "montenegro": "Montenegro",
    "north macedonia": "North Macedonia",
    "macedonia": "North Macedonia",
    "bosnia": "Bosnia and Herzegovina",
    "moldova": "Moldova",
    "kosovo": "Kosovo",
    "belarus": "Belarus",
    "armenia": "Armenia",
    "liechtenstein": "Liechtenstein",
    "monaco": "Monaco",
    # native-language names
    "deutschland": "Germany",
    "espana": "Spain",
    "italia": "Italy",
    "nederland": "Netherlands",
    "osterreich": "Austria",
    "schweiz": "Switzerland",
    "suisse": "Switzerland",
    "polska": "Poland",
    "sverige": "Sweden",
    "norge": "Norway",
    "danmark": "Denmark",
    "suomi": "Finland",
    "cesko": "Czech Republic",
}
# ISO 3166 alpha-2 codes some ATSs put in the country field ("ee" for Tallinn).
EUROPE_ISO2 = {
    "gb",
    "ie",
    "de",
    "fr",
    "es",
    "pt",
    "it",
    "nl",
    "be",
    "ch",
    "at",
    "se",
    "no",
    "dk",
    "fi",
    "pl",
    "cz",
    "ro",
    "gr",
    "hu",
    "rs",
    "hr",
    "bg",
    "sk",
    "ee",
    "lv",
    "lt",
    "ua",
    "is",
    "lu",
    "mt",
    "si",
    "cy",
    "al",
    "me",
    "mk",
    "ba",
    "md",
    "xk",
}
EUROPE_COUNTRY_RE = re.compile(
    r"\b(" + "|".join(re.escape(c) for c in EUROPE_COUNTRIES) + r")\b", re.IGNORECASE
)
EUROPE_CITIES = {
    "london": ("London", "UK"),
    "manchester": ("Manchester", "UK"),
    "edinburgh": ("Edinburgh", "UK"),
    "birmingham, uk": ("Birmingham", "UK"),
    "dublin": ("Dublin", "Ireland"),
    "berlin": ("Berlin", "Germany"),
    "munich": ("Munich", "Germany"),
    "hamburg": ("Hamburg", "Germany"),
    "frankfurt": ("Frankfurt", "Germany"),
    "cologne": ("Cologne", "Germany"),
    "paris": ("Paris", "France"),
    "lyon": ("Lyon", "France"),
    "madrid": ("Madrid", "Spain"),
    "barcelona": ("Barcelona", "Spain"),
    "lisbon": ("Lisbon", "Portugal"),
    "porto": ("Porto", "Portugal"),
    "milan": ("Milan", "Italy"),
    "rome": ("Rome", "Italy"),
    "amsterdam": ("Amsterdam", "Netherlands"),
    "rotterdam": ("Rotterdam", "Netherlands"),
    "brussels": ("Brussels", "Belgium"),
    "zurich": ("Zurich", "Switzerland"),
    "geneva": ("Geneva", "Switzerland"),
    "vienna": ("Vienna", "Austria"),
    "stockholm": ("Stockholm", "Sweden"),
    "oslo": ("Oslo", "Norway"),
    "copenhagen": ("Copenhagen", "Denmark"),
    "helsinki": ("Helsinki", "Finland"),
    "warsaw": ("Warsaw", "Poland"),
    "krakow": ("Krakow", "Poland"),
    "prague": ("Prague", "Czech Republic"),
    "bucharest": ("Bucharest", "Romania"),
    "athens": ("Athens", "Greece"),
    "budapest": ("Budapest", "Hungary"),
    "reykjavik": ("Reykjavik", "Iceland"),
    "vilnius": ("Vilnius", "Lithuania"),
    "bristol": ("Bristol", "UK"),
    "kyiv": ("Kyiv", "Ukraine"),
    "kiev": ("Kyiv", "Ukraine"),
    "dusseldorf": ("Dusseldorf", "Germany"),
    "munchen": ("Munich", "Germany"),
    "koln": ("Cologne", "Germany"),
    "stuttgart": ("Stuttgart", "Germany"),
    "leipzig": ("Leipzig", "Germany"),
    "dresden": ("Dresden", "Germany"),
    "nuremberg": ("Nuremberg", "Germany"),
    "nurnberg": ("Nuremberg", "Germany"),
    "karlsruhe": ("Karlsruhe", "Germany"),
    "lisboa": ("Lisbon", "Portugal"),
    "tallinn": ("Tallinn", "Estonia"),
    "riga": ("Riga", "Latvia"),
    "kaunas": ("Kaunas", "Lithuania"),
    "sofia": ("Sofia", "Bulgaria"),
    "belgrade": ("Belgrade", "Serbia"),
    "novi sad": ("Novi Sad", "Serbia"),
    "zagreb": ("Zagreb", "Croatia"),
    "ljubljana": ("Ljubljana", "Slovenia"),
    "bratislava": ("Bratislava", "Slovakia"),
    "tirana": ("Tirana", "Albania"),
    "skopje": ("Skopje", "North Macedonia"),
    "sarajevo": ("Sarajevo", "Bosnia and Herzegovina"),
    "podgorica": ("Podgorica", "Montenegro"),
    "chisinau": ("Chisinau", "Moldova"),
    "cluj-napoca": ("Cluj-Napoca", "Romania"),
    "cluj": ("Cluj-Napoca", "Romania"),
    "iasi": ("Iasi", "Romania"),
    "timisoara": ("Timisoara", "Romania"),
    "wroclaw": ("Wroclaw", "Poland"),
    "gdansk": ("Gdansk", "Poland"),
    "poznan": ("Poznan", "Poland"),
    "lodz": ("Lodz", "Poland"),
    "brno": ("Brno", "Czech Republic"),
    "seville": ("Seville", "Spain"),
    "malaga": ("Malaga", "Spain"),
    "bilbao": ("Bilbao", "Spain"),
    "toulouse": ("Toulouse", "France"),
    "nantes": ("Nantes", "France"),
    "bordeaux": ("Bordeaux", "France"),
    "lille": ("Lille", "France"),
    "marseille": ("Marseille", "France"),
    "grenoble": ("Grenoble", "France"),
    "eindhoven": ("Eindhoven", "Netherlands"),
    "utrecht": ("Utrecht", "Netherlands"),
    "the hague": ("The Hague", "Netherlands"),
    "antwerp": ("Antwerp", "Belgium"),
    "ghent": ("Ghent", "Belgium"),
    "gothenburg": ("Gothenburg", "Sweden"),
    "malmo": ("Malmo", "Sweden"),
    "aarhus": ("Aarhus", "Denmark"),
    "espoo": ("Espoo", "Finland"),
    "tampere": ("Tampere", "Finland"),
    "cork": ("Cork", "Ireland"),
    "galway": ("Galway", "Ireland"),
    "glasgow": ("Glasgow", "UK"),
    "leeds": ("Leeds", "UK"),
    "belfast": ("Belfast", "UK"),
    "cardiff": ("Cardiff", "UK"),
    "turin": ("Turin", "Italy"),
    "torino": ("Turin", "Italy"),
    "milano": ("Milan", "Italy"),
    "roma": ("Rome", "Italy"),
    "bologna": ("Bologna", "Italy"),
    "basel": ("Basel", "Switzerland"),
    "lausanne": ("Lausanne", "Switzerland"),
    "graz": ("Graz", "Austria"),
    "wien": ("Vienna", "Austria"),
    "valletta": ("Valletta", "Malta"),
    "limassol": ("Limassol", "Cyprus"),
    "nicosia": ("Nicosia", "Cyprus"),
    "thessaloniki": ("Thessaloniki", "Greece"),
    "lviv": ("Lviv", "Ukraine"),
    "kharkiv": ("Kharkiv", "Ukraine"),
    "warszawa": ("Warsaw", "Poland"),
    "praha": ("Prague", "Czech Republic"),
}
EUROPE_CITY_RE = re.compile(
    r"\b("
    + "|".join(re.escape(c) for c in sorted(EUROPE_CITIES, key=len, reverse=True))
    + r")\b",
    re.IGNORECASE,
)

# Defensive: catch other-continent (non-US, non-Europe) signals so they don't
# fall through to "unknown" and get misread as ambiguous-but-maybe-US/EU.
# Split into countries and cities: an explicit US state beats a same-named
# foreign *city* ("Melbourne, Florida", "Vancouver, WA") but not a foreign
# *country* mention, which signals a genuine multi-country string.
# "(?<!new )mexico" keeps "New Mexico" from reading as Mexico.
OTHER_COUNTRY_RE = re.compile(
    r"\b(india|singapore|australia|canada|ontario|alberta|quebec|british columbia|"
    r"japan|china|hong kong|taiwan|korea|philippines|indonesia|malaysia|thailand|"
    r"vietnam|new zealand|south africa|(?<!new )mexico|brazil|brasil|argentina|colombia|"
    r"chile|peru|costa rica|panama|uruguay|ecuador|guatemala|dominican republic|"
    r"venezuela|bolivia|paraguay|el salvador|honduras|nicaragua|jamaica|"
    r"nigeria|kenya|egypt|israel|uae|united arab emirates|saudi arabia|qatar|bahrain|"
    r"kuwait|oman|jordan|lebanon|morocco|tunisia|algeria|ghana|ethiopia|uganda|"
    r"rwanda|tanzania|turkey|turkiye|kazakhstan|uzbekistan|pakistan|bangladesh|"
    r"sri lanka|nepal)\b",
    re.IGNORECASE,
)
OTHER_CITY_RE = re.compile(
    r"\b(bangalore|bengaluru|mumbai|delhi|new delhi|hyderabad|pune|chennai|kolkata|"
    r"ahmedabad|gurgaon|gurugram|noida|sydney|melbourne|brisbane|perth|toronto|"
    r"vancouver|montreal|calgary|ottawa|mississauga|waterloo|edmonton|"
    r"tokyo|osaka|beijing|shanghai|shenzhen|guangzhou|taipei|seoul|manila|jakarta|"
    r"kuala lumpur|bangkok|hanoi|ho chi minh|auckland|cape town|johannesburg|"
    r"sao paulo|belo horizonte|rio de janeiro|buenos aires|bogota|medellin|santiago|"
    r"lima|montevideo|quito|monterrey|guadalajara|lagos|nairobi|cairo|tel aviv|"
    r"dubai|abu dhabi|riyadh|jeddah|doha|amman|beirut|casablanca|accra|addis ababa|"
    r"kampala|kigali|istanbul|ankara|karachi|lahore|dhaka|colombo|almaty|tashkent)\b",
    re.IGNORECASE,
)
# US state codes that are also ISO country codes ("Bangalore, IN" is India,
# "Toronto, CA" is Canada) -- these only count as a US state when no foreign
# city is named alongside them.
COUNTRY_CODE_LIKE_STATES = {
    "AL",
    "AR",
    "CA",
    "CO",
    "DE",
    "GA",
    "ID",
    "IL",
    "IN",
    "MA",
    "MD",
    "ME",
    "MN",
    "MT",
    "NE",
    "PA",
    "SC",
    "VA",
}

# Genuinely carries zero location signal -- a human reviewing "Distributed" or
# "Location TBD" has nothing more to go on than the classifier does, so these
# auto-accept as unknown rather than sitting in the review queue forever.
NON_INFORMATIVE_RE = re.compile(
    r"^\s*(distributed|location\s*tbd|international|multiple locations?|"
    r"blank,?\s*blank|various|n/?a|tbd|see (job )?description|worldwide)\s*$|"
    r"^\s*blank,blank,",
    re.IGNORECASE,
)


@dataclass
class LocationClassification:
    city: (
        str | None
    )  # canonical display name, or None if not resolved to a specific city
    state: str  # state/region code, "" if not applicable
    country: str  # best-guess country name, "" if unknown
    region: str  # "us" | "europe" | "other" | "remote" | "unknown"
    is_confident: (
        bool  # False -> route to the "confusing" review file instead of trusting this
    )


def classify_location(location: str) -> LocationClassification:
    loc = fold((location or "").strip())

    if not loc:
        return LocationClassification(None, "", "", "unknown", is_confident=False)
    if BARE_REMOTE_RE.match(loc):
        return LocationClassification(None, "", "", "remote", is_confident=True)
    if NON_INFORMATIVE_RE.match(loc):
        return LocationClassification(None, "", "", "unknown", is_confident=True)
    if BARE_WORKPLACE_TYPE_RE.match(loc):
        return LocationClassification(None, "", "", "unknown", is_confident=True)

    other_country = OTHER_COUNTRY_RE.search(loc)
    other_city = OTHER_CITY_RE.search(loc)
    other = other_country or other_city
    other_region_word = OTHER_REGION_WORD_RE.search(loc)
    europe_country = EUROPE_COUNTRY_RE.search(loc) or EUROPE_REGION_WORD_RE.search(loc)
    europe_city = EUROPE_CITY_RE.search(loc)
    us_state_abbr = STATE_ABBR_RE.search(loc)
    us_state_name = STATE_NAME_RE.search(loc)
    us_country = (
        US_COUNTRY_RE.search(loc)
        or US_BARE_ABBR_RE.search(loc)
        or REMOTE_US_RE.search(loc)
        or US_REGION_PHRASE_RE.search(loc)
    )
    us_city = MAJOR_CITY_RE.search(loc)
    global_remote = GLOBAL_REMOTE_RE.search(loc)

    # A state-level match (explicit ", ST" or a full state name paired with an
    # explicit US country mention) is a much stronger signal than a solitary
    # bare-city name that happens to collide with a same-named foreign city
    # ("Vienna, Virginia, United States" vs. "Vienna, Austria") -- let the
    # state win over a bare europe_city coincidence instead of bailing to
    # "ambiguous". Doesn't override a genuine second-country mention
    # (europe_country/other/other_region_word), since that's a real
    # multi-location string, not a name collision.
    #
    # A full state name with an explicit US mention, or a state code that
    # can't be a country code, also beats a same-named foreign city
    # ("Melbourne, Florida, United States", "Vancouver, WA").
    abbr_is_safe = bool(us_state_abbr) and (
        us_state_abbr.group(1).upper() not in COUNTRY_CODE_LIKE_STATES
        or not (other_city or europe_city)
    )
    strong_us = abbr_is_safe or bool(us_state_name and us_country)
    # "United States" spelled out plus a state settles it even when the town
    # shares a country's name ("Lebanon, Ohio, United States", "Ontario,
    # California, United States", "Macedonia, OH, United States").
    explicit_us = bool(
        (US_COUNTRY_RE.search(loc) or US_BARE_ABBR_RE.search(loc))
        and (us_state_abbr or us_state_name)
    )
    if explicit_us or (
        strong_us and not (europe_country or other_country or other_region_word)
    ):
        state = (
            us_state_abbr.group(1).upper()
            if us_state_abbr
            else US_STATES[us_state_name.group(1).lower()]
        )
        return LocationClassification(
            None, state, "United States", "us", is_confident=True
        )

    # A country-code-like state ("IN", "CA") next to a foreign city is the
    # country code, not a US state -- it doesn't count as a US signal.
    us_hit = bool(abbr_is_safe or us_state_name or us_country or us_city)
    europe_hit = bool(europe_country or europe_city)
    other_hit = bool(other or other_region_word)

    # Mixed signals that survived splitting. Within one place-string these
    # are usually name collisions ("San Jose, Costa Rica"), so an explicitly
    # named country wins over a city name. With no country named on either
    # side (a real multi-place string without separators), prefer US, then
    # Europe -- the most useful bucket for a US job search.
    if sum([other_hit, europe_hit, us_hit]) > 1:
        if (other_country or other_region_word) and not europe_country:
            return LocationClassification(None, "", "", "other", is_confident=True)
        if europe_country and not (other_country or other_region_word):
            return LocationClassification(None, "", "", "europe", is_confident=True)
        if us_hit:
            return LocationClassification(None, "", "", "us", is_confident=True)
        return LocationClassification(None, "", "", "europe", is_confident=True)

    if other_region_word:
        return LocationClassification(None, "", "", "other", is_confident=True)
    if other:
        return LocationClassification(None, "", "", "other", is_confident=True)

    if us_city:
        city, state = US_CITIES[us_city.group(1).lower()]
        return LocationClassification(
            city, state, "United States", "us", is_confident=True
        )
    if us_state_name:
        return LocationClassification(
            None,
            US_STATES[us_state_name.group(1).lower()],
            "United States",
            "us",
            is_confident=True,
        )
    if us_country:
        return LocationClassification(
            None, "", "United States", "us", is_confident=True
        )

    if europe_city:
        city, country = EUROPE_CITIES[europe_city.group(1).lower()]
        return LocationClassification(city, "", country, "europe", is_confident=True)
    if europe_country:
        # .get() with a fallback, not direct indexing: europe_country can
        # also come from EUROPE_REGION_WORD_RE ("europe", "european union"),
        # which isn't a key in EUROPE_COUNTRIES (that dict only holds actual
        # country names) -- those matches don't resolve to a specific country.
        country = EUROPE_COUNTRIES.get(europe_country.group(1).lower(), "")
        return LocationClassification(None, "", country, "europe", is_confident=True)

    if global_remote:
        return LocationClassification(None, "", "", "remote", is_confident=True)

    # No recognized place at all -- bucket as Other rather than queue it for
    # manual review ("Statistician Network", an unlisted city).
    return LocationClassification(None, "", "Other", "other", is_confident=True)


# Separators between distinct places. " or " / " and " must be lowercase
# words: "OR" is Oregon in "Portland, OR". Comma is handled separately below.
LOCATION_SEPARATOR_RE = re.compile(r"\s*(?:\||;|/|&|\+)\s*|\s+(?:and|or)\s+")
REMOTE_PAREN_RE = re.compile(r"^(remote)\s*[\(\[]\s*(.+?)\s*[\)\]]?$", re.IGNORECASE)


def _split_city_state_pairs(part: str) -> list[str]:
    """ "San Francisco, CA, New York, NY" -> two places. Only splits when every
    second token is a US state code, so "Albuquerque, New Mexico, United
    States" stays one place."""
    tokens = [t.strip() for t in part.split(",") if t.strip()]
    if len(tokens) >= 4 and len(tokens) % 2 == 0:
        if all(t.upper() in STATE_ABBRS for t in tokens[1::2]):
            return [f"{c}, {s}" for c, s in zip(tokens[0::2], tokens[1::2])]
    return [part]


# Names that contain a separator but are one place.
UNSPLITTABLE_NAMES = ("bosnia & herzegovina", "trinidad & tobago", "antigua & barbuda")


def _top_level_split(text: str) -> list[str]:
    """Split on LOCATION_SEPARATOR_RE, ignoring separators inside parentheses
    ("Canada - Remote (ON, AB, BC, or NS Only)" is one place) and inside
    UNSPLITTABLE_NAMES. Works on a masked copy so cut points map back to the
    original text."""
    masked = list(text)
    depth = 0
    for i, ch in enumerate(text):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(depth - 1, 0)
        elif depth:
            masked[i] = "_"
    lowered = text.lower()
    for name in UNSPLITTABLE_NAMES:
        start = lowered.find(name)
        if start >= 0:
            for i in range(start, start + len(name)):
                masked[i] = "_"
    pieces, last = [], 0
    for m in LOCATION_SEPARATOR_RE.finditer("".join(masked)):
        pieces.append(text[last : m.start()])
        last = m.end()
    pieces.append(text[last:])
    return pieces


def split_location_string(location: str) -> list[str]:
    """Split a free-text location listing several places into one string per
    place. A single place comes back as a one-item list."""
    text = (location or "").strip()
    if not text:
        return []
    if NON_INFORMATIVE_RE.match(fold(text)):  # "N/A" is not two places
        return [text]
    remote = REMOTE_PAREN_RE.match(text)
    if remote and LOCATION_SEPARATOR_RE.search(remote.group(2)):
        inner = LOCATION_SEPARATOR_RE.split(remote.group(2))
        return [f"Remote - {p.strip(' ,')}" for p in inner if p.strip(" ,")]
    parts = []
    for piece in _top_level_split(text):
        piece = piece.strip(" ,")
        if piece:
            parts.extend(_split_city_state_pairs(piece))
    if any(len(p) < 2 for p in parts):  # a stray fragment: don't trust the split
        return [text]
    seen, out = set(), []
    for p in parts:
        if p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out or [text]


def country_to_region(country: str) -> str:
    """For dicts that already carry structured country data (Ashby's
    postalAddress.addressCountry) -- trust the given country/city rather than
    re-deriving them from a string, but still need a region bucket."""
    c = fold((country or "").strip().lower())
    if not c:
        return "unknown"
    if c in ("us", "usa", "united states", "united states of america"):
        return "us"
    if c in ("gbr", "deu", "fra", "esp", "prt", "ita", "nld", "irl", "pol", "swe"):
        return "europe"
    if (
        c in EUROPE_COUNTRIES
        or c in EUROPE_ISO2
        or c in {v.lower() for v in EUROPE_COUNTRIES.values()}
    ):
        return "europe"
    return "other"


def classify_location_dict(loc: dict) -> dict:
    """Enrich a {"city", "state", "country"} dict (as built by
    fetch_postings.py's single_location/split_locations/ashby_locations) with
    a region bucket, and canonicalize the city if it looks like a raw
    free-text fragment rather than already-structured ATS data.

    Structured data (country already present, e.g. from Ashby's
    postalAddress) is trusted as-is -- only region gets added. A bare city
    string with no country (the common case for Greenhouse/Lever, and
    Ashby's own bare-location fallback) gets run through classify_location();
    its result overrides city/state/country only when confident, otherwise
    the original raw fragment is kept (so no data is lost) with region left
    "unknown" for later manual review.
    """
    if loc.get("country"):
        return {**loc, "region": country_to_region(loc["country"])}

    result = classify_location(loc.get("city", ""))
    if result.is_confident:
        return {
            "city": result.city or loc.get("city", ""),
            "state": result.state or loc.get("state", ""),
            "country": result.country or loc.get("country", ""),
            "region": result.region,
        }
    return {**loc, "region": "unknown"}


def expand_location_dict(loc: dict) -> list[dict]:
    """classify_location_dict(), but a free-text city string that lists
    several places becomes one dict per place. Structured entries (country
    present) are never split."""
    if loc.get("country"):
        return [classify_location_dict(loc)]
    parts = split_location_string(loc.get("city", ""))
    if len(parts) <= 1:
        return [classify_location_dict(loc)]
    out, seen = [], set()
    for part in parts:
        d = classify_location_dict({"city": part, "state": "", "country": ""})
        key = (d.get("city", ""), d.get("state", ""), d.get("country", ""))
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


# Broad "employs engineers" signal for company-level flagging -- deliberately
# WIDER than score_bay_area_postings.py's SWE_TITLE_PATTERNS (which is scoped
# to the candidate's resume fit and excludes DevOps/SRE/QA/Data/ML/Security
# on purpose). For "does this company have real engineering headcount",
# those disciplines should count; only non-technical titles that happen to
# use the word "engineer" (Sales/Solutions/Support/Field/Release Engineer)
# are excluded.
#
# "Developer"/"Programmer" count too (added 2026-12-01): many companies title
# SWE roles "Full-Stack Software Developer" and never use "engineer" -- 287
# active companies (e.g. Finni Health) were invisible to ranking because of
# it. The non-software "developer" titles (business developer, DevRel,
# curriculum/content developer, energy project developer, CNC programmer)
# are excluded below.
ENGINEERING_TITLE_RE = re.compile(r"\bengineer(ing)?\b", re.IGNORECASE)
NON_ENGINEERING_TITLE_RE = re.compile(
    r"sales engineer|solutions? engineer|support engineer|field engineer|"
    r"release engineer|customer engineer|reliability engineer.{0,20}\(?sales|"
    r"revenue engineer|deal engineer",
    re.IGNORECASE,
)
# Only consulted when the title did NOT already match ENGINEERING_TITLE_RE, so
# e.g. "DevRel Engineer" / "CNC Controls Engineer" keep counting as before.
DEVELOPER_TITLE_RE = re.compile(r"\bdeveloper\b|\bprogrammer\b", re.IGNORECASE)
NON_SOFTWARE_DEVELOPER_TITLE_RE = re.compile(
    r"business developer|developer relations|developer advoca|devrel|"
    r"developer marketing|developer community|developer ecosystem|"
    r"developer evangel|curriculum developer|content developer|"
    r"course developer|instructional developer|project developer|"
    r"real estate developer|land developer|cnc|machinist|plc programmer",
    re.IGNORECASE,
)
# Cheap DB-side prefilter (Posting.title__iregex) matching a superset of what
# is_engineering_title() accepts; the Python check is still applied after.
ENGINEERING_TITLE_DB_PREFILTER = r"engineer|developer|programmer"


def is_engineering_title(title: str) -> bool:
    if ENGINEERING_TITLE_RE.search(title):
        return not NON_ENGINEERING_TITLE_RE.search(title)
    return bool(DEVELOPER_TITLE_RE.search(title)) and not (
        NON_SOFTWARE_DEVELOPER_TITLE_RE.search(title)
    )
