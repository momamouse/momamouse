import os
import re
import json
import requests
import random
from flask import session
from datetime import datetime

from logger import setup_logger
logger = setup_logger(__name__)

#----------------------------------------------------------------------------#
#                            APP GLOBAL VARS
#----------------------------------------------------------------------------#
def get_mam_id():
    from settings import SettingsDB
    settings = SettingsDB().get_settings("app")
    return settings.get("mam_id")

# DEFAULT_PASSWORD = "admin123"
WELCOME_MESSAGES = ["Momamouse is running this House 🏡",
                    "Because reading is what?! Fundamental! 📖👓",
                    "It's giving... MOTHER! 👑",
                    "MOTHER! HAS ARRIVED! 👽🪭",
                    "When You're Good To Mama... 👠",
                    "Momamouse is mothering 💅",
                    "CALL ME MOTHER 📞✨",
                    "I ❤️ MoM",
                    "There's a mouse loose inside this hoose! 🐁",
                    "Shhh... I'm reading 🤫",
                    "The library is open! 💅",
                    "Knowledge is power! 💪",
                    "Words have power. 💬",
                    "Open a book, open your mind. 🧠",
                    "Reading is a passport to countless adventures. 🗺️",
                    "A book is a dream that you hold in your hand. 💭",
                    "Today a reader, tomorrow a leader. 👨‍🏫",
                    "The more that you read, the more things you will know. The more that you learn, the more places you'll go. 📚",
                    "Reading gives us someplace to go when we have to stay where we are. 🧘‍♀️",
                    "A reader lives a thousand lives before he dies . . . The man who never reads lives only one. 🙇‍♂️",
                    "I do believe something very magical can happen when you read a good book. ✨",
                    "Reading is to the mind what exercise is to the body. 🏃‍♀️",
                    "No matter how busy you may think you are, you must find time for reading, or surrender yourself to self-chosen ignorance. 🤔",
                    "A house without books is like a room without windows. 🏠",
                    "I have always imagined that Paradise will be a kind of library.  स्वर्ग",
                    "There is more treasure in books than in all the pirate's loot on Treasure Island. 🏴‍☠️",
                    "It is a great thing to start life with a small number of really good books which are your very own. 💖",
                    "Books are a uniquely portable magic. 🪄",
                    "The world was hers for the reading. 🌍",
                    "That's the thing about books. They let you travel without moving your feet. 🚶‍♀️",
                    "A book is a gift you can open again and again. 🎁",
                    "Once you learn to read, you will be forever free. 🗽",
                    "There is no friend as loyal as a book. 🤝",
                    "The only thing you absolutely have to know, is the location of the library. 📍",
                    "You can find magic wherever you look. Sit back and relax, all you need is a book. 🧙‍♂️",
                    "If you have a garden and a library, you have everything you need. 🌳",
                    "A classic is a book that has never finished saying what it has to say. 🗣️",
                    "You know you've read a good book when you turn the last page and feel a little as if you have lost a friend. 😢",
                    "In the case of good books, the point is not to see how many of them you can get through, but rather how many can get through to you. 🎯",
                    "Reading is dreaming with open eyes. 👀",
                    "Books are the quietest and most constant of friends; they are the most accessible and wisest of counselors, and the most patient of teachers. 👨‍🏫",
                    "A book is a version of the world. If you do not like it, you can always change it. 🌎",
                    "There are worse crimes than burning books. One of them is not reading them. 🔥",
                    "Books and doors are the same thing. You open them, and you go through to another world. 🚪",
                    "I guess there are never enough books. 🤷‍♀️",
                    "Fairy tales are more than true: not because they tell us that dragons exist, but because they tell us that dragons can be beaten. 🐉",
                    "A book is a device to ignite the imagination. 💡",
]

#----------------------------------------------------------------------------#
#
#                            MAM GLOBAL VARS
#
#----------------------------------------------------------------------------#

MAM_BASE_URL = "https://myanonamouse.net"
MAM_API_URL = f"{MAM_BASE_URL}/api/v1"
MAM_LOGIN_URL = f"{MAM_BASE_URL}/takelogin.php"
MAM_LOGOUT_URL = f"{MAM_BASE_URL}/logout.php"
MAM_ACCOUNT_URL = f"{MAM_BASE_URL}/u.php"
MAM_ACCOUNT_EDIT_URL = f"{MAM_BASE_URL}/usercp.php?action=personal"
MAM_BOOK_URL = f"{MAM_BASE_URL}/t/"
MAM_SEARCH_URL = f"{MAM_BASE_URL}/tor/js/loadSearch"
MAM_FREELEECH_URL = f"{MAM_BASE_URL}/tor/browse.php?cat=fl"

#----------------------------------------------------------------------------#
#
#                            APP GLOBAL VARS
#
#----------------------------------------------------------------------------#

DEFAULT_PASSWORD = "admin123"

#----------------------------------------------------------------------------#
# ENV Variables
#----------------------------------------------------------------------------#

def get_bool_env(env_name):
    if not os.getenv(env_name):
        return False
    else:
        if os.environ[env_name].lower() == "true":
            return True
        else:
            return False

TZ = os.getenv('TZ', 'UTC')

# Can be overridden for local dev
CONFIG_DIR = os.getenv('CONFIG_DIR', '/config')

# API Configuration
API_RATE_LIMIT = os.environ.get('API_RATE_LIMIT', '100 per hour')

#----------------------------------------------------------------------------#
# Credentials
#----------------------------------------------------------------------------#

# CREDS_JSON_PATH = "/config/creds.json"
# EMPTY_CREDS_JSON = {
#     "MAM":{
#         "mam_email":"",
#         "mam_password":""
#     }
# }

# if os.path.exists(CREDS_JSON_PATH):
#     with open(CREDS_JSON_PATH, 'r') as f:
#         creds = json.load(f)

#     # MAM CREDENTIALS
#     MAM_EMAIL = creds['MAM']['mam_email']
#     MAM_PASSWORD = creds['MAM']['mam_password']

#     if MAM_EMAIL and MAM_PASSWORD:
#         COVERS_ENABLED = True
#     else:
#         COVERS_ENABLED = False
# else:
#     with open(CREDS_JSON_PATH, 'w') as f:
#         (json.dump(EMPTY_CREDS_JSON, f, indent=4))

#     MAM_EMAIL = None
#     MAM_PASSWORD = None
#     COVERS_ENABLED = False

#----------------------------------------------------------------------------#
#
#                                  DATABASES
#
#----------------------------------------------------------------------------#

SCHEMA_DIR = os.getcwd() + "/db_schemas/"

#----------------------------------------------------------------------------#
# Settings
#----------------------------------------------------------------------------#

# SETTINGS_DB = "/config/settings.db"
# SETTINGS_DB_SCHEMA = SCHEMA_DIR + "settings_schema.sql"

#----------------------------------------------------------------------------#
# Cache 
#----------------------------------------------------------------------------#

CACHE_DIR = os.getcwd() + "/cache"
CACHE_SCHEMA = SCHEMA_DIR + "cache_schema.sql"
CACHE_DB = f"{CACHE_DIR}/cache.db"
THUMBNAIL_CACHE_DIR = f"{CACHE_DIR}/thumbnails/"

#----------------------------------------------------------------------------#
# Connection
#----------------------------------------------------------------------------#

CONNECTION_DB = f'{CONFIG_DIR}/connection.db'
CONNECTION_SCHEMA = SCHEMA_DIR + "connection_schema.sql"

#----------------------------------------------------------------------------#
# Bonus store purchases
#----------------------------------------------------------------------------#

PURCHASES_DB = f'{CONFIG_DIR}/purchases.db'
PURCHASES_SCHEMA = SCHEMA_DIR + "purchases_schema.sql"

#----------------------------------------------------------------------------#
#
#                                    ASSETS
#
#----------------------------------------------------------------------------#

PLACEHOLDER_COVER_DIR = os.getcwd() + "/static/assets/"
PLACEHOLDER_COVER_FILENAME = "placeholder_cover.png"
PLACEHOLDER_COVER_PATH = PLACEHOLDER_COVER_DIR + PLACEHOLDER_COVER_FILENAME

#----------------------------------------------------------------------------#
# MAM CONSTANTS
#----------------------------------------------------------------------------#

STATS_UPDATE_INTERVAL = 60 * 60 # Time in seconds the script should wait until sending another statistics update
RESULT_CACHE_INTERVAL = 60 * 30 # Time in seconds the script should wait until sending another identical query to one previously made
TIME_BETWEEN_FAILED_LOGINS = 60 * 5 # Default 5 Minutes
MAX_SESSION_AGE = 60 * 60 # Time in seconds the script should wait until generating another login session
MANUAL_PING_COOLDOWN = 60 * 10  # Min time between manual pings (admins can override)
STATS_REFRESH_COOLDOWN = 60 * 5  # Min time between manual stats refreshes (admins can override)
STATS_RETRY_AFTER_FAILURE = 60 * 5  # Wait this long after a failed stats fetch before trying again
PING_INTERVAL_MINUTES = 65  # dynamicSeedbox is limited to once an hour, 65 to allow for clock drift
MAM_COOKIE_LIFETIME_DAYS = 30  # mam_id expires 30 days after MAM issues it
MAM_EXPIRY_WARNING_DAYS = 25  # Warn when the mam_id hasn't been rotated for this many days
UNREACHABLE_PINGS_BEFORE_ALERT = 3  # Failed pings before sending an alert

# Bonus store prices & limits
BP_PER_UPLOAD_GB = 500
BP_PER_VIP_WEEK = 1250
MIN_UPLOAD_GB = 50 # "Automated spenders are limited to buying at least 50 GB of upload at a time"
VIP_CAP_DAYS = 90 # VIP can't be bought beyond 90 days from now
VIP_MIN_PURCHASE_DAYS = 7 # "Min VIP is 1 week purchased for Automated methods"
VIP_ELIGIBLE_CLASSES = ("Power User", "VIP") # Classes that can buy VIP
PURCHASE_CHECK_INTERVAL_MINUTES = 60 # How often the purchase automation wakes up
PURCHASE_FAILURE_BACKOFF_HOURS = 12  # Wait this long before retrying a purchase that failed

MAM_MAIN_CATS = {
    "Audiobooks":13,
    "Ebooks":14,
    "Musicology":15,
    "Radio":16
}

MAM_BASE_URL = "https://www.myanonamouse.net"

#----------------------------------------------------------------------------#
#
#                                FUNCTIONS       
#
#----------------------------------------------------------------------------#

def date_standard_to_universal(date) -> str:
    """Returns date given in DD.MM.YYYY format to YYYY-MM-DD"""
    try:
        return datetime.strptime(date, '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        return datetime.strptime(date, '%d.%m.%Y').strftime('%Y-%m-%d')

def date_universal_to_standard(date) -> str:
    """ Returns date given in YYYY-MM-DD format to DD.MM.YYYY """
    match = re.match(r'\d{2}.\d{2}.\d{4}', date)
    if match:
        return date
    else:
        return datetime.strptime(date, '%Y-%m-%d').strftime('%d.%m.%Y')
    
def get_top_banner_info() -> tuple[str, dict]:
    from mam_api import get_user_data
    from ping_mam import PingScheduler
    # Get next run time from PingScheduler
    next_run = PingScheduler.get_next_run_time()
    # Get MAM Stats
    mam_stats = get_user_data()
    if not mam_stats:
        mam_stats = PLACEHOLDER_STATS

    return next_run, mam_stats

def get_random_welcome_message() -> str:
    last_messages = session.get('last_welcome_messages', [])

    # Generate a new message that isn't in the last 3 messages
    new_message = random.choice(WELCOME_MESSAGES)
    while new_message in last_messages:
        new_message = random.choice(WELCOME_MESSAGES)

    # Update the session to store the new message, maintaining only the last 3
    last_messages.append(new_message)
    if len(last_messages) > 3:
        last_messages.pop(0)  # Remove the oldest message to keep the list size at 3

    session['last_welcome_messages'] = last_messages
    return new_message

#----------------------------------------------------------------------------#
#
#                         3RD PARTY INTEGRATIONS
#
#----------------------------------------------------------------------------#

DISCORD_WEBHOOK = "" # Discord webhook link for notifications (leave blank to disable)

#----------------------------------------------------------------------------#
#
#                             ERROR MESSAGES
#
#----------------------------------------------------------------------------#

PLACEHOLDER_STATS = {
    "username":"Err",
    "classname":"Err",
    "ratio":"Err",
    "unsat":{
        "count":"Err",
        "limit":"Err"
    },
    "seedbonus":"Err",
    "downloaded":"Err"
}

ERROR_NO_ID = f"""
<h3 style="margin-left: 10vw; margin-right: 10vw; color: #3b4544;"><b>No MAM_ID was provided</b> to Momamouse either as an environment variable, or entered manually in the Web UI.</h3>
<br>
<h4 style="margin-bottom: 2rem; font-weight: bolder;">If you don't already have a MAM_ID:</h4>

<ul style="text-align: left; margin-left: 18vw; margin-right: 18vw;">
    <li>Login in to <a href="https://www.myanonamouse.net">MyAnonamouse</a></li>
    <li>Navigate to Preferences -> Security</li>
    <ul>
        <li><b>If you have already enabled a session to travel across IP addresses,</b> click <b>'View IP Lock session cookie'</b> (Note: This will generate a MAM_ID for the existing session)</li>
        <li><b>Otherwise,</b> choose the session you wish to use and click <b>Allow this session to Travel across ISPs</b></li>
    </ul>
    <li>You will then be provided a log string of random characters and this is your MAM_ID</li>
    <li>Make note of this key as you won't be able to see it again without generating a new one</li>
    <li>Copy & Paste this key into the MAM_ID section of your docker-compose, without quotation marks around it</li>
    <li>Enjoy! 😊</li>
</ul>
"""

def error_html_no_response_stats(mam_id: str) -> str:
    from html import escape
    mam_id = escape(mam_id or "")
    return f"""
<h3 style="margin-left: 10vw; margin-right: 10vw; color: #3b4544;">The following MAM_ID provided ({mam_id}) likely either contains a <b>typo or has become invalid</b></h3>
<br>
<h4 style="margin-bottom: 2rem; font-weight: bolder;">If you can't find any errors in your MAM_ID, try generated a new one by:</h4>

<ul style="text-align: left; margin-left: 18vw; margin-right: 18vw;">
    <li>Login in to <a href="https://www.myanonamouse.net">MyAnonamouse</a></li>
    <li>Navigate to Preferences -> Security</li>
    <ul>
        <li><b>If you have already enabled a session to travel across IP addresses,</b> click <b>'View IP Lock session cookie'</b> (Note: This will generate a MAM_ID for the existing session)</li>
        <li><b>Otherwise,</b> choose the session you wish to use and click <b>Allow this session to Travel across ISPs</b></li>
    </ul>
    <li>You will then be provided a log string of random characters and this is your MAM_ID</li>
    <li>Make note of this key as you won't be able to see it again without generating a new one</li>
    <li>Copy & Paste this key into the MAM_ID section of your docker-compose, without quotation marks around it</li>
    <li>Enjoy! 😊</li>
</ul>
"""