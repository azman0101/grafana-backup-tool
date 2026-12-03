import os


# expanduser works on every OS and does not raise when HOME is unset (e.g. some containers / CI)
homedir = os.path.expanduser("~")

PKG_NAME = "grafana-backup"
PKG_VERSION = "1.6.0"
JSON_CONFIG_PATH = "{0}/.grafana-backup.json".format(homedir)
