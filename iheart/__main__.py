import argparse
import json
import os
import re
import sys
import traceback
from collections import OrderedDict, namedtuple
from datetime import datetime


from .stations import (
	iHeartLiveStation,
	iHeartSongStation,
	iHeartArtistStation,
	LocalPlaylist,

	aNONradio,
	InternetRadio
)

from .stations.iheart_radio import client as iheart_client

from .player import vlc_is_installed
from .colors import Colors
from .storage import iRadio_Storage
from .conf import ConfigurationManager
from . import __version__


try:
	from msvcrt import getch
except ImportError:
	import termios
	import tty
	def getch(): # getchar(), getc(stdin)  #PYCHOK flake
		if not sys.stdin.isatty():
			return sys.stdin.read(1)
		fd = sys.stdin.fileno()
		old = termios.tcgetattr(fd)
		try:
			tty.setraw(fd)
			return sys.stdin.read(1)
		finally:
			termios.tcsetattr(fd, termios.TCSADRAIN, old)


printjson = lambda j: print(json.dumps(j, indent=4, default=str))
wipeline = lambda:sys.stdout.write("\33[2K\r")
app_msg_color = lambda m: Colors.colorize(m, Colors.YELLOW, bold=False)
app_critical_color = lambda m: Colors.colorize(m, Colors.RED, bold=False)

CategoryControl = namedtuple('CategoryControl', ['name', 'shorthand'])


WELCOME_MSG = '''Welcome to iHeart cli player (v{})!
Type '?' during playback to show available commands.'''.format(__version__)



def _print_error(msg):
	print(" {} {}".format(
		Colors.colorize("x", Colors.RED, bold=True),
		Colors.colorize(msg, Colors.GRAY, bold=False),
	))


def _parse_choice(value, size):
	"""Return a valid zero-based choice, or ``None`` for invalid input."""
	if not isinstance(value, str) or not value.isdecimal():
		return None
	try:
		choice = int(value)
	except ValueError: # Python may limit the number of digits in an integer.
		return None
	if choice < 0 or choice >= size:
		return None
	return choice





class ExitException(Exception):
	pass




class iHeart(object):

	TRACKS = 'tracks'
	ARTISTS = 'artists'
	STATIONS = 'stations'

	# # other choices - Not implemented yet
	# PLAYLISTS = 'playlists'
	# ALBUMS = 'albums'
	# PODCASTS = "podcasts"
	# FEATURED_STATIONS = "featuredStations"
	# TALKSHOWS = "talkShows"
	# TALKTHEMES = "talkThemes"

	def __init__(self, uuid_filepath):
		self._uuid_filepath = uuid_filepath
		self.user = None
		self.user_id = None

	def _ensure_login(self):
		if self.user is None:
			user = iheart_client.ilogin(uuid_filepath=self._uuid_filepath)
			self.user_id = user['profileId']
			self.user = user

	def search(self, keyword, category=None, startIndex=0):
		if category is None:
			category = self.ARTISTS

		if category == self.STATIONS:
			station_class = iHeartLiveStation
		elif category == self.ARTISTS:
			station_class = iHeartArtistStation
		elif category == self.TRACKS:
			station_class = iHeartSongStation
		else:
			# return search_res['results'][category]
			raise NotImplementedError("'{}' not implemented yet".format(category))

		self._ensure_login()
		search_res = iheart_client.isearch(keyword, startIndex=startIndex)
		results = search_res.get('results') if isinstance(search_res, dict) else None
		category_results = results.get(category) if isinstance(results, dict) else None
		if not isinstance(category_results, list):
			raise ValueError("Search response did not contain '{}' results".format(category))

		out = []
		for result in category_results:
			if not isinstance(result, dict):
				raise ValueError("Search response contained an invalid '{}' result".format(category))
			station_data = dict(result)
			station_data['user_id'] = self.user_id
			out.append(station_class(station_data))
		return out




class iHeart_CLI(iHeart):

	PLAYLISTS = 'playlists' # this is not iHeart playlists. it is used for local playlists implemented in stations/iheart_radio/playlist.py
	LIVE_PRESETS = 'live-presets'
	ANON = 'aNONradio'
	INTERNET = 'internet-radio'

	CATEGORIES = OrderedDict({
		iHeart.ARTISTS: CategoryControl('Artist Radio', 'a'),
		iHeart.TRACKS: CategoryControl('Song Radio', 's'),
		iHeart.STATIONS: CategoryControl("Live Radio", 'l'),
		# non-iheart station types
		PLAYLISTS: CategoryControl('Playlists', 'p'),
		LIVE_PRESETS: CategoryControl('Saved Live Stations', 'v'),
		ANON: CategoryControl('aNONradio.net', 'n'),
		INTERNET: CategoryControl('internet-radio.com', 'i'),
	})

	COMMON_CONTROLS = OrderedDict({
		'?': 'help',
		'p': 'pause-play',
		'n': 'next',
		'r': 'repeat-track-toggle',
		't': 'record-segment-toggle',
		'i': 'information',
		'+': 'add-to-playlist',
		'l': 'list-last-search',
		's': 'search-station',
		'c': 'change-category',
		'v': 'choose-live-preset',
		'b': 'back-to-menu',
		'q': 'exit',
		' ': 'pause-play', # <SPACEBAR> implied (will not display in help)
		'\r': 'print-current', # <RETURN> (will not display in help)
	})

	CONTROLS = COMMON_CONTROLS.copy() # this copy might be modified downstream according to type of station

	def __init__(self, config_manager: ConfigurationManager):
		datadir = config_manager.get_datadir()
		uuid_file = os.path.join(datadir, "iheart-api.uuid")
		super().__init__(uuid_filepath=uuid_file)
		self.store = iRadio_Storage(
			config_manager=config_manager,
			supported_stations=[
				iHeartArtistStation,
				iHeartLiveStation,
				iHeartSongStation,
				LocalPlaylist,
				aNONradio,
				InternetRadio,
			]
		)
		self.station_list = []
		self._station = None
		self.recordings_dir = os.path.join(datadir, "recordings")
		os.makedirs(self.recordings_dir, exist_ok=True)
		self._debug = os.environ.get('RADIO_DEBUG') == "1"


	def print_help(self):
		wipeline()
		for cmd, action in self.CONTROLS.items():
			if cmd.strip() != '': # ignore the implied controls that cannot be printed
				print("\t", app_msg_color(cmd), "  ", action)

	@property
	def category(self):
		# category getter to convert current station to it's category
		if isinstance(self.station, iHeartLiveStation):
			return self.STATIONS
		# ArtistStation should be checked for after checking for it's subclasses - SongStation and Playlist
		elif isinstance(self.station, iHeartSongStation):
			return self.TRACKS
		elif isinstance(self.station, LocalPlaylist):
			return self.PLAYLISTS
		elif isinstance(self.station, iHeartArtistStation):
			return self.ARTISTS
		elif isinstance(self.station, aNONradio):
			return self.ANON
		elif isinstance(self.station, InternetRadio):
			return self.INTERNET
		else:
			return None


	@property
	def station(self):
		return self._station

	@station.setter
	def station(self, station):
		# Modifying controls based on selected station type
		self.CONTROLS = self.COMMON_CONTROLS.copy()
		if isinstance(station, LocalPlaylist):
			self.CONTROLS['s'] = 'shuffle-playlist-toggle' # No search when in playlists, instead, use 's' for shuffle
			self.CONTROLS['l'] = 'list-playlist-tracks' # List tracks when in playlists
			self.CONTROLS['j'] = 'jump-to-track' # Jump to track by index in playlist
			self.CONTROLS['d'] = 'delete-from-playlist' # Delete track from playlist
		elif isinstance(station, iHeartLiveStation):
			del self.CONTROLS['r'] # Cannot repeat track in live stations
			del self.CONTROLS['n'] # Live streams cannot skip ahead
			self.CONTROLS['+'] = 'save-live-preset'
		elif isinstance(station, (aNONradio, InternetRadio)):
			del self.CONTROLS['+'] # Cannot add live stations to playlists
			del self.CONTROLS['r'] # Cannot repeat track in aNONradio stations
			del self.CONTROLS['s'] # Cannot search track in aNONradio stations
			del self.CONTROLS['l'] # Cannot list last search in aNONradio stations
			del self.CONTROLS['n'] # Cannot forward / go next in aNONradio stations

		self.CONTROLS.move_to_end('q') # make exit / quit the last option
		self._station = station


	def station_picker(self, category=None, keyword=None, force=True):
		# wrapper to pick category and accordingly select station
		if category is None:
			category = self.choose_category(force=force)
			if category is None:
				return None

		if category == self.ANON:
			return aNONradio()

		if category == self.INTERNET:
			return InternetRadio()

		if category == self.LIVE_PRESETS:
			return self.choose_live_preset()

		elif category == self.PLAYLISTS:
			# highjacking playlist category for Json stored implementation
			return self.choose_playlist()
		else:
			return self.search_stations(category=category, keyword=keyword)


	def choose_category(self, force=True):
		while True:
			print("Pick a category -")
			pl = self.store.get_playlists()
			playlist_count = sum(bool(tracks) for tracks in pl.values())
			cats_consts = {}
			for c, ctrl in self.CATEGORIES.items():
				if c==self.PLAYLISTS and playlist_count==0:
					continue
				cats_consts[ctrl.shorthand] = c

				print("\t", app_msg_color(str(ctrl.shorthand)), ")", ctrl.name)
			choice = input("Pick (q quit): ").strip().lower()
			if choice in ('b', 'q'):
				if force:
					raise ExitException("Exit!")
				return None
			if choice == '':
				choice = next(iter(cats_consts)) # default choice
			elif choice not in cats_consts:
				_print_error("Invalid choice!")
				if force:
					continue
				return None
			return cats_consts[choice]


	def choose_playlist(self):
		try:
			print("Choose playlist -")
			pl = self.store.get_playlists()
			pl_names = [name for name, tracks in pl.items() if tracks]
			if not pl_names:
				_print_error("No playlists with tracks available!")
				return None
			for i, s in enumerate(pl_names):
				plen_disp = ''
				if s in pl:
					plen = len(pl[s])
					plen_comment = "tracks" if plen>1 else "track"
					plen_disp = "[{} {}]".format(plen, plen_comment)
				print("\t", app_msg_color(str(i)), ")", s, plen_disp)

			choice = input("Choice (b back): ").strip().lower()
			if choice == 'b':
				return None
			if choice == '':
				choice_index = 0 # default choice
			else:
				choice_index = _parse_choice(choice, len(pl_names))
			if choice_index is None:
				_print_error("Invalid choice!")
				raise Exception("Invalid choice!")
			return self.get_playlist_as_station(playlist_name=pl_names[choice_index])
		except Exception as e:
			if self._debug: print(e)
			return None


	def choose_live_preset(self):
		try:
			presets = self.store.get_live_presets()
			stations = [self.store.station_from_dict(preset) for preset in presets.values()]
			if not stations:
				_print_error("No saved live stations available!")
				return None
			return self._select_station(stations)
		except Exception as e:
			_print_error("Could not load saved live stations: {}".format(e))
			if self._debug:
				traceback.print_exc()
		return None


	def choose_last_played(self):
		last_played = self.store.get_last_played()
		if not isinstance(last_played, dict) or not last_played:
			return None

		is_playlist = last_played.get('__name__') == LocalPlaylist.__name__
		if is_playlist:
			name = last_played.get('name')
			if not isinstance(name, str) or not self.store.get_playlists().get(name):
				return None

		station_name = (
			last_played.get('name')
			or last_played.get('__name__')
			or 'previous station'
		)
		choice = input(
			"Listen to previously played station '{}' (Y/n): ".format(station_name)
		).strip().lower()
		if choice not in ('', 'y', 'yes'):
			return None

		try:
			if is_playlist:
				# The snapshot in last_played may predate playlist edits.
				return self.get_playlist_as_station(station_name)
			return self.store.station_from_dict(last_played)
		except Exception as e:
			_print_error("Previously played station is unavailable")
			if self._debug:
				traceback.print_exc()
		return None


	def _recording_path(self):
		name = getattr(self.station, 'name', None) or 'station'
		name = re.sub(
			r'[^A-Za-z0-9._-]+', '_', str(name)
		).strip('._') or 'station'
		stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
		path = os.path.join(
			self.recordings_dir, '{}-{}.mp3'.format(stamp, name)
		)
		counter = 1
		while os.path.exists(path):
			path = os.path.join(
				self.recordings_dir,
				'{}-{}-{}.mp3'.format(stamp, name, counter)
			)
			counter += 1
		return path


	def toggle_recording(self):
		"""Start or stop a recording of the currently playing stream."""
		if self.station is None:
			return None
		try:
			if self.station.is_recording():
				path = self.station.stop_recording()
				print(app_msg_color("Recording saved: {}".format(path)))
				return path

			path = self._recording_path()
			self.station.start_recording(path)
			print(app_msg_color("Recording started: {}".format(path)))
			return path
		except Exception as e:
			_print_error("Recording failed: {}".format(e))
			if self._debug:
				traceback.print_exc()
			return None


	def _stop_station(self, station):
		"""Stop a station without masking the error that triggered cleanup."""
		if station is None:
			return
		try:
			station.stop()
		except Exception:
			if self._debug:
				traceback.print_exc()


	def search_stations(self, category, keyword=None):
		try:
			if keyword is None:
				keyword = input("Search {} (b back): ".format(self.CATEGORIES[category].name))
				if keyword.strip().lower() == 'b':
					return None
			if not keyword.strip():
				raise Exception("No keyword provided")
			return self.list_current_stations(
				getter=lambda startIndex: self.search(
					keyword.strip(), category=category, startIndex=startIndex
				)
			)
		except Exception as e:
			_print_error("Search failed: {}".format(e))
			if self._debug:
				traceback.print_exc()
		return None


	def list_current_stations(self, getter=None, auto_select_single=True):
		"""Browse the last search, or fetch pages starting at the current result count."""
		if getter is not None:
			self.station_list = []
			print(app_msg_color("Enter 'm' to list more results."))
		elif not self.station_list:
			_print_error("Nothing found")
			return None
		elif len(self.station_list) == 1 and auto_select_single:
			return self.station_list[0]
		return self._select_station(self.station_list, getter)


	def _select_station(self, stations, getter=None):
		is_playing = self.station is not None and self.station.is_playing()
		prompt = "Choice: " if is_playing else f"Choice {app_msg_color('(default 0)')}: "
		while True:
			start = 0
			if getter is not None:
				start = len(stations)
				try:
					page = list(getter(start) or [])
				except Exception as e:
					_print_error("Search failed: {}".format(e))
					if self._debug:
						traceback.print_exc()
					return None
				if not page:
					if not stations:
						_print_error("Nothing found")
						return None
					print(app_msg_color("No more results."))
					getter = None
				stations.extend(page)

			for i in range(start, len(stations)):
				print("\t", app_msg_color(str(i)), ")", stations[i].name)

			choice = input(prompt).strip().lower()
			if choice == 'b':
				return None
			if choice == 'm' and getter is not None:
				continue
			if choice == '' and not is_playing:
				return stations[0]
			index = _parse_choice(choice, len(stations))
			if index is None:
				_print_error("Invalid choice!")
				return None
			return stations[index]


	def add_to_playlist(self):
		try:
			print("Add track to playlist -")
			pl = self.store.get_playlists()
			pl_names = list(pl.keys()) + ['( New Playlist )']
			for i, s in enumerate(pl_names):
				plen_disp = ''
				if s in pl:
					plen = len(pl[s])
					plen_comment = "tracks" if plen>1 else "track"
					plen_disp = "[{} {}]".format(plen, plen_comment)
				print("\t", app_msg_color(str(i)), ")", s, plen_disp)

			choice = input("Choice (b back): ").strip().lower()
			if choice == 'b':
				return None
			choice_index = _parse_choice(choice, len(pl_names))
			if choice_index is None:
				_print_error("Invalid choice!")
				raise Exception("Invalid choice!")
			elif choice_index == len(pl_names)-1:
				new_pl = input("Name the new playlist: ").strip()
				if new_pl:
					separators = {os.path.sep, os.path.altsep, '/', '\\'} - {None}
					if (
						new_pl in ('.', '..')
						or any(separator in new_pl for separator in separators)
					):
						_print_error("Playlist name cannot contain path separators")
						return None
					self.store.add_to_playlist(playlist_name=new_pl, track=self.station)
					print(app_msg_color("+ {}".format(new_pl)))
				else:
					_print_error("No playlist name provided!")
			else:
				pl = pl_names[choice_index]
				self.store.add_to_playlist(playlist_name=pl, track=self.station)
				print(app_msg_color("+ {}".format(pl)))

		except Exception as e:
			_print_error(str(e))
			if self._debug:
				traceback.print_exc()


	def save_live_preset(self):
		if not isinstance(self.station, iHeartLiveStation):
			return None
		try:
			self.store.save_live_preset(self.station)
			print(app_msg_color("+ {}".format(self.station.name)))
		except Exception as e:
			_print_error(str(e))
			if self._debug:
				traceback.print_exc()


	def delete_from_playlist(self):
		'''deletes current track from playlist'''
		if not isinstance(self.station, LocalPlaylist) or self.station.now_playing_id is None: # only works if current station is a playlist
			return None
		try:
			cur_track_id = self.station.now_playing_id
			choice = input(app_msg_color(f"Delete current track from '{self.station.name}'? (y/n/b): ")).strip().lower()
			if choice == 'b':
				return None
			if choice not in ('y','n'):
				_print_error("Invalid choice!")
				return None

			if choice == 'y':
				if self.station.now_playing_id != cur_track_id:
					_print_error("Track changed. Deletion cancelled.")
					return None
				self.store.delete_from_playlist_by_id(playlist_name=self.station.name, track_id=cur_track_id)
				print(app_critical_color("- {}".format(self.station.name)))
				playlist = self.station
				try:
					if len(playlist.track_list) > 1:
						playlist.forward()
				except Exception as e:
					_print_error("Could not play the next track: {}".format(e))
					self._stop_station(playlist)
					self.station = None
				finally:
					playlist.remove_track(cur_track_id)
				if not playlist.track_list:
					self._stop_station(playlist)
					self.station = None
		except Exception as e:
			_print_error("Playlist update failed: {}".format(e))
			if self._debug:
				traceback.print_exc()
		return None


	def get_playlist_as_station(self, playlist_name):
		try:
			pl = self.store.get_playlists()
			if playlist_name not in pl:
				_print_error("Playlist '{}' not found!".format(playlist_name))
				return None
			pl_dict = {'name': playlist_name, 'track_dict_list': list(pl[playlist_name].values())}
			if not pl_dict['track_dict_list']:
				_print_error("Playlist '{}' is empty!".format(playlist_name))
				return None
			return LocalPlaylist(pl_dict)
		except Exception as e:
			if self._debug: print(e)
		return None


	def playlist_jump_to_track(self):
		try:
			print("Jump to track -")
			for i, t in enumerate(self.station.track_list):
				print("\t", app_msg_color(str(i)), ")", t)

			choice = input("Choice (b back): ").strip().lower()
			if choice == 'b':
				return None
			choice_index = _parse_choice(choice, len(self.station.track_list))
			if choice_index is None:
				_print_error("Invalid choice!")
				raise Exception("Invalid choice!")
			self.station.jump_to(choice_index)
		except Exception as e:
			if self._debug: print(e)


	def get_command(self):
		cmd = getch().lower()
		if not cmd:
			return 'exit'
		if isinstance(cmd, bytes): cmd = cmd.decode('utf-8', errors='ignore')
		if cmd in ('\x03', '\x04'): # Ctrl-C and Ctrl-D in raw mode
			return 'exit'
		return (self.CONTROLS.get(cmd) or '').lower()


	def run_cli(self, search_tuple=(None, None)):
		cmd = ''
		new_station = None

		input_category, search_term = search_tuple
		prompt_last_played = input_category is None and search_term is None
		try:
			while True:
				if new_station is not None:
					self._stop_station(self.station)
					self.station = new_station
					new_station = None
					continue # This will restart the while loop to make sure everything is setup correctly

				if self.station is None:
					if prompt_last_played:
						prompt_last_played = False
						new_station = self.choose_last_played()
						if new_station is not None:
							continue
					new_station = self.station_picker(category=input_category, keyword=search_term)
					if new_station is None:
						# no search results found. clearing input_category and search_term
						input_category = None
						search_term = None
					continue # This will restart the while loop to make sure everything is setup correctly

				if not self.station.is_playing() and not self.station.is_paused(): # station is not None
					print(self.station) # NOTE this is the main print statement that is seen on screen
					self.station.on_track_change(self.store.now_playing)
					self.station.play()
					self.store.update_last_played(self.station)
					continue # This will restart the while loop to make sure everything is setup correctly

				# Cancelling a picker should leave playback (including pause) alone.
				while new_station is None:
					# show_time(True) installs a fresh callback. Remove the previous
					# callback first so repeated key presses do not multiply output.
					self.station.show_time(False)
					self.station.show_time(True)
					cmd = self.get_command()
					wipeline()
					if cmd == '':
						continue

					elif cmd == 'exit':
						raise ExitException("Exit!")

					elif cmd == 'print-current':
						self.station.show_time(False)
						if hasattr(self.station, 'current_track'):
							print(self.station.current_track)
						else:
							print(self.station)

					elif cmd == 'change-category':
						self.station.show_time(False)
						new_station = self.station_picker(force=False)

					elif cmd == 'back-to-menu':
						self.station.show_time(False)
						self._stop_station(self.station)
						self.station = None
						input_category, search_term = None, None
						break

					elif cmd == 'choose-live-preset':
						self.station.show_time(False)
						new_station = self.choose_live_preset()

					elif cmd == 'pause-play':
						if self.station.is_playing():
							self.station.toggle_pause(True)
							sys.stdout.write("paused\r")
						else:
							self.station.toggle_pause(False)

					elif cmd == 'list-playlist-tracks': # Only for playlist mode
						print(self.station)
						print("[", end="")
						print(*["\n\t{}. {}".format(i,t) for i,t in enumerate(self.station.track_list)])
						print("]")

					elif cmd == 'jump-to-track': # Only for playlist mode
						self.station.show_time(False)
						self.playlist_jump_to_track()

					elif cmd == 'list-last-search': # No search when in playlists
						self.station.show_time(False)
						new_station = self.list_current_stations()

					elif cmd == 'search-station': # No search when in playlists
						self.station.show_time(False)
						new_station = self.search_stations(category=self.category)

					elif cmd == 'shuffle-playlist-toggle':
						self.station.toggle_shuffle()
						self.station.show_time(False)
						print(app_msg_color("Shuffle on" if self.station.shuffle else "Shuffle off"))

					elif cmd == 'repeat-track-toggle':
						self.station.toggle_repeat()
						self.station.show_time(False)
						print(app_msg_color("Repeat on" if self.station.repeat else "Repeat off"))

					elif cmd == 'record-segment-toggle':
						self.station.show_time(False)
						self.toggle_recording()

					elif cmd == 'information':
						printjson(self.station.info())

					elif cmd == 'next':
						self.station.forward()

					elif cmd == 'help':
						self.print_help()

					elif cmd == 'add-to-playlist':
						self.station.show_time(False)
						self.add_to_playlist()

					elif cmd == 'save-live-preset':
						self.station.show_time(False)
						self.save_live_preset()

					elif cmd == 'delete-from-playlist':
						self.station.show_time(False)
						self.delete_from_playlist()
						if self.station is None:
							input_category, search_term = None, None
							break
		finally:
			station = self.station
			self.station = None
			self._stop_station(station)




def main():
	parser = argparse.ArgumentParser("iheart")
	parser.add_argument("-v", '--version', help="show version and exit", action="store_true")
	parser.add_argument("-d", '--debug', help="enable debug messages", action="store_true")
	parser.add_argument("-c", '--config-path', help="show config path and exit", action="store_true")
	parser.add_argument('--no-color', help="disable color output", action="store_true")

	group = parser.add_mutually_exclusive_group(required=False)
	group.add_argument("-a", "--artist", help="search Artist radio with provided artist name")
	group.add_argument("-s", "--song", help="search Song radio with provided song name")
	group.add_argument("-l", "--live", help="search Live radio with provided station name")
	group.add_argument("-p", "--playlist", help="play selected local playlist (exact name required)")
	group.add_argument("-n", "--anon", help="play aNONradio.net", action="store_true")
	group.add_argument("-i", "--internet-radio", help="play internet-radio.com", action="store_true")

	parser.add_argument("--shuffle", help="start playlist in shuffle mode (only works when --playlist is specified)", action='store_true')
	args = parser.parse_args()
	if args.shuffle and args.playlist is None:
		parser.error("--shuffle requires --playlist")

	if args.debug:
		os.environ['RADIO_DEBUG'] = "1"
	else:
		os.environ['RADIO_DEBUG'] = "0"

	if args.version:
		print(__version__)
		return None

	config_manager = ConfigurationManager()

	if args.config_path:
		print(config_manager.conffile)
		return None

	if not vlc_is_installed():
		print("Error: VLC Media Player is required but not installed. Please install it and try again!")
		print("It can be installed from https://www.videolan.org/\n")
		return 1

	Colors.DISABLED = args.no_color or not Colors.supported()

	# setup category and search term if provided
	if args.artist is not None:
		category = iHeart_CLI.ARTISTS
		search_term = args.artist

	elif args.song is not None:
		category = iHeart_CLI.TRACKS
		search_term = args.song

	elif args.live is not None:
		category = iHeart_CLI.STATIONS
		search_term = args.live

	elif args.playlist is not None:
		category = iHeart_CLI.PLAYLISTS
		search_term = args.playlist

	elif args.anon is True:
		category = iHeart_CLI.ANON
		search_term = None

	elif args.internet_radio is True:
		category = iHeart_CLI.INTERNET
		search_term = None

	else:
		category = None
		search_term = None


	try:
		# Welcome message
		print(app_msg_color(WELCOME_MSG))
		radio = iHeart_CLI(config_manager)
		if category == iHeart_CLI.PLAYLISTS:
			# set the playlist if name is correct, else will be set to None
			radio.station = radio.get_playlist_as_station(search_term)
			if radio.station is None:
				return 1
			if args.shuffle:
				radio.station.toggle_shuffle()
		radio.run_cli(search_tuple=(category, search_term))

	except EOFError:
		print()
	except KeyboardInterrupt:
		print("KeyboardInterrupt")
	except ExitException as e:
		print(e)
	except Exception:
		print("An error occurred. Use --debug to print error details.")
		if args.debug:
			traceback.print_exc()
		return 1
	return 0



if __name__ == "__main__":
	exit(main())
