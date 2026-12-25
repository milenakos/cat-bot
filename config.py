import os

# discord bot token
TOKEN = os.environ["TOKEN"]

# db password for postgres
# user - cat_bot, database - cat_bot, port - default
DB_HOST = os.environ.get("psql_host", "127.0.0.1")
DB_PASS = os.environ.get("psql_password", "")

# git repo web link, no leading / (used for getting some images)
# you can leave as is if you dont plan to change the images
GIT_REPO_LINK = "https://raw.githubusercontent.com/milenakos/cat-bot/main"

#
# all the following are optional (setting to None will disable the feature)
#

# theme for cat catching emojis, set to None for the default set
# can be "birthday", "halloween", or "old"; see emojis.py to download a theme
EMOJI: None | str = None

# dsn of a sentry-compatible service for error logging
SENTRY_DSN = os.environ.get("sentry_dsn")

# top.gg vote webhook verification secret, setting this to None disables all voting stuff
WEBHOOK_VERIFY = os.environ.get("webhook_verify")

# shared secret for the catbot.shop purchase claim API
CATBOT_CLAIM_API_KEY = os.environ.get("CATBOT_CLAIM_API_KEY")

# top.gg modern (v1) token to post stats, commands and fetch fallback votes
TOP_GG_MODERN_TOKEN = os.environ.get("top_gg_modern_token")

# wordnik api key for /define command
WORDNIK_API_KEY = os.environ.get("wordnik_api_key")

# only post stats if server count is above this, to prevent wrong stats
MIN_SERVER_SEND = 250_000

# channel id for server count pulses, formerly db backups
BACKUP_ID = 1060545763194707998

# channel to store supporter/custom cat images, can also be used for moderation purposes
DONOR_CHANNEL_ID = 1249343008890028144

# cat bot will also log all rain uses/movements here
# cat!rain commands here can be used without author check and will dm reciever a thanks message
RAIN_CHANNEL_ID = 1278705994536321157

# channel for reports of inappropriate supporter perks
REPORT_CHANNEL_ID = 967080927937323138


# config.py is used as a place to store persistent data, do not modify these
# only set defaults when missing so importlib.reload doesn't wipe them
filtered_errors = globals().get("filtered_errors", [])
battle = globals().get("battle", {})
belated_catchers = globals().get("belated_catchers", {})
cat_cought_rain = globals().get("cat_cought_rain", {})
rain_starter = globals().get("rain_starter", {})
CLUSTERING: bool = globals().get("CLUSTERING", False)
CLUSTERING_ZERO: bool = globals().get("CLUSTERING_ZERO", False)
HARD_RESTART_TIME: float = globals().get("HARD_RESTART_TIME", 0)
SOFT_RESTART_TIME: float = globals().get("SOFT_RESTART_TIME", 0)
