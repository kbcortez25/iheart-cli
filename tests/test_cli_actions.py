import contextlib
import io
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from iheart.__main__ import ExitException, getch, iHeart_CLI, iHeart, _parse_choice, main
from iheart.colors import Colors
from iheart.stations import Station, iHeartLiveStation
from iheart.stations.base import Track
import iheart.player as player_module
from iheart.conf import _get_directories


class ConfigStub:
    def __init__(self, datadir):
        self._datadir = datadir
        self.conffile = os.path.join(datadir, "iheartcli.ini")

    def get_datadir(self):
        return self._datadir

    def get_bool(self, key, default):
        return default

    def get_int(self, key, default):
        return default


class StationStub:
    name = "Morning / News"

    def __init__(self):
        self.recording_path = None

    def is_recording(self):
        return self.recording_path is not None

    def start_recording(self, path):
        self.recording_path = path
        return path

    def stop_recording(self):
        path = self.recording_path
        self.recording_path = None
        return path


class FailingStation(StationStub):
    def start_recording(self, path):
        raise RuntimeError("stream unavailable")


class MediaStub:
    def __init__(self):
        self.options = []

    def add_option(self, option):
        self.options.append(option)


class RecorderStub:
    def __init__(self):
        self.media = None
        self.played = False
        self.stopped = False
        self.released = False

    def set_media(self, media):
        self.media = media

    def play(self):
        self.played = True

    def get_state(self):
        return player_module.vlc.State.Playing

    def stop(self):
        self.stopped = True

    def release(self):
        self.released = True


class InstanceStub:
    def __init__(self):
        self.media = MediaStub()
        self.recorder = RecorderStub()

    def media_new(self, mrl):
        return self.media

    def media_player_new(self):
        return self.recorder


class CliActionsTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.cli = iHeart_CLI(ConfigStub(self.tempdir.name))

    def tearDown(self):
        self.tempdir.cleanup()

    def test_windows_directories_use_appdata_without_home(self):
        data_dir, config_dir = _get_directories(
            {
                "APPDATA": r"C:\Users\Test\AppData\Roaming",
                "USERPROFILE": r"C:\Users\Test",
            },
            platform="nt",
        )

        self.assertEqual(
            data_dir,
            r"C:\Users\Test\AppData\Roaming\iheartcli",
        )
        self.assertEqual(config_dir, data_dir)

    def test_macos_directories_keep_xdg_defaults(self):
        data_dir, config_dir = _get_directories(
            {"HOME": "/Users/test"},
            platform="darwin",
        )

        self.assertEqual(data_dir, "/Users/test/.local/share/iheartcli")
        self.assertEqual(config_dir, "/Users/test/.config/iheartcli")

    def test_record_toggle_starts_and_stops_recording(self):
        station = StationStub()
        self.cli.station = station

        started = self.cli.toggle_recording()
        self.assertEqual(started, station.recording_path)
        self.assertTrue(started.startswith(os.path.join(self.tempdir.name, "recordings")))
        self.assertIn("Morning_News", started)
        self.assertTrue(started.endswith(".mp3"))

        stopped = self.cli.toggle_recording()
        self.assertEqual(stopped, started)
        self.assertIsNone(station.recording_path)

    def test_record_toggle_reports_failure(self):
        self.cli.station = FailingStation()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = self.cli.toggle_recording()

        self.assertIsNone(result)
        self.assertIn("Recording failed", output.getvalue())

    def test_player_recording_configures_and_releases_vlc_output(self):
        instance = InstanceStub()
        fake_vlc = SimpleNamespace(
            State=SimpleNamespace(Playing="playing", Ended="ended", Stopped="stopped")
        )
        with tempfile.TemporaryDirectory() as directory, patch.object(
            player_module, "vlc", fake_vlc
        ):
            player = player_module.VLCPlayer("https://example.test/live")
            player.inst = instance
            player.plr = object()
            path = player.start_recording(os.path.join(directory, "segment.mp3"))

            self.assertTrue(instance.recorder.played)
            self.assertIn(":sout=#transcode", instance.media.options[0])
            self.assertEqual(player.stop_recording(), path)
            self.assertTrue(instance.recorder.stopped)
            self.assertTrue(instance.recorder.released)

    def test_search_rejects_response_without_requested_category(self):
        radio = iHeart("unused.uuid")
        with patch("iheart.__main__.iheart_client.ilogin", return_value={"profileId": "1"}), \
             patch("iheart.__main__.iheart_client.isearch", return_value={"results": {}}):
            with self.assertRaises(ValueError):
                radio.search("missing", category=iHeart.TRACKS)

    def test_search_does_not_mutate_api_result(self):
        radio = iHeart("unused.uuid")
        result = {"id": "42", "title": "Song", "artistName": "Artist", "artistId": "7"}
        with patch("iheart.__main__.iheart_client.ilogin", return_value={"profileId": "1"}), \
             patch("iheart.__main__.iheart_client.isearch", return_value={"results": {"tracks": [result]}}):
            radio.search("song", category=iHeart.TRACKS)

        self.assertNotIn("user_id", result)

    def test_choice_parser_rejects_non_decimal_numeric_strings(self):
        self.assertEqual(_parse_choice("1", 3), 1)
        self.assertIsNone(_parse_choice("²", 3))
        self.assertIsNone(_parse_choice("3", 3))
        self.assertIsNone(_parse_choice("9" * 5000, 3))

    def test_search_accepts_generator_results(self):
        station = SimpleNamespace(name="Station")
        self.cli.station_list = []
        with patch("builtins.input", return_value="0"):
            result = self.cli.list_current_stations(
                getter=lambda start: (item for item in [station])
            )

        self.assertIs(result, station)

    def test_empty_search_result_does_not_prompt_for_selection(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = self.cli.list_current_stations(getter=lambda start: [])

        self.assertIsNone(result)
        self.assertIn("Nothing found", output.getvalue())

    def test_playlist_name_with_path_separator_is_rejected(self):
        station = StationStub()
        self.cli.station = station
        with patch.object(self.cli.store, "add_to_playlist") as add_to_playlist, \
             patch("builtins.input", side_effect=["0", "../unsafe"]):
            self.cli.add_to_playlist()

        add_to_playlist.assert_not_called()

    def test_shuffle_requires_playlist(self):
        with patch.object(sys, "argv", ["iheart", "--shuffle"]):
            with self.assertRaises(SystemExit) as raised:
                main()

        self.assertEqual(raised.exception.code, 2)


class NavigationTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.config = ConfigStub(stack.enter_context(tempfile.TemporaryDirectory()))
        self.cli = iHeart_CLI(self.config)

    def start_playlist(self, count=2):
        for i in range(count):
            self.cli.store.add_to_playlist("Morning", {
                "__id__": i, "streamUrl": "https://example.test/{}".format(i),
                "content": {"id": i, "title": str(i), "artistName": "Artist", "albumName": "Album"},
            })
        playlist = self.cli.get_playlist_as_station("Morning")
        self.cli.station = playlist
        self.cli.store.update_last_played(playlist)
        # Exercise the real playlist iterator without starting VLC.
        playlist.get_player = Mock()
        with patch.object(Station, "play"):
            playlist.play()
        return playlist

    def test_end_of_results_still_allows_selection(self):
        stations = [SimpleNamespace(name=name) for name in ("First", "Second")]
        getter = Mock(side_effect=[stations, []])
        with patch("builtins.input", side_effect=["m", "1"]):
            selected = self.cli.list_current_stations(getter)
        self.assertIs(selected, stations[1])
        self.assertEqual([call.args[0] for call in getter.call_args_list], [0, 2])

    def test_explicit_search_for_b_is_not_a_back_command(self):
        station = SimpleNamespace(name="B")
        with patch.object(self.cli, "search", return_value=[station]), patch("builtins.input", return_value=""):
            self.assertIs(self.cli.search_stations(iHeart.ARTISTS, "B"), station)
        with patch.object(self.cli, "search") as search, patch("builtins.input", return_value="b"):
            self.assertIsNone(self.cli.search_stations(iHeart.ARTISTS))
            search.assert_not_called()

    def test_missing_track_metadata_prints_with_color(self):
        track = Track({"streamUrl": "https://example.test", "content": {"id": 1}})
        with patch.object(Colors, "DISABLED", False):
            self.assertIn("Unknown artist", str(track))

    def test_cancelled_menu_keeps_live_stream_paused(self):
        station = iHeartLiveStation({"id": 1, "name": "Live"})
        self.cli.station = station
        station.is_playing = Mock(side_effect=[True, True, False, False])
        station.toggle_pause = Mock()
        station.show_time = Mock()
        station.play = Mock(side_effect=AssertionError("stream restarted"))
        with patch.object(self.cli, "get_command", side_effect=["pause-play", "choose-live-preset", "exit"]), \
             self.assertRaises(ExitException):
            self.cli.run_cli()
        station.toggle_pause.assert_called_once_with(True)
        station.play.assert_not_called()

    def test_browsing_presets_preserves_last_search(self):
        self.cli.station_list = [SimpleNamespace(name="Search result")]
        self.cli.store.save_live_preset(iHeartLiveStation({"id": 1, "name": "Preset"}))
        with patch("builtins.input", return_value="b"):
            self.assertIsNone(self.cli.choose_live_preset())
        self.assertEqual(self.cli.list_current_stations().name, "Search result")

    def test_resume_uses_saved_playlist_after_deletion(self):
        self.start_playlist()
        with patch("builtins.input", return_value="y"), patch.object(Station, "play"):
            self.cli.delete_from_playlist()
            resumed = iHeart_CLI(self.config).choose_last_played()
        self.assertEqual([track.id for track in resumed.track_list], [1])

    def test_empty_playlist_cannot_be_resumed(self):
        self.start_playlist(count=1)
        with patch("builtins.input", return_value="y"):
            self.cli.delete_from_playlist()
            self.assertIsNone(iHeart_CLI(self.config).choose_last_played())

    def test_failed_playback_after_deletion_keeps_queue_in_sync(self):
        playlist = self.start_playlist()
        with patch("builtins.input", return_value="y"), patch.object(Station, "play", side_effect=TimeoutError):
            self.cli.delete_from_playlist()
        self.assertIsNone(self.cli.station)
        self.assertEqual([track.id for track in playlist.track_list], [1])
        self.assertEqual(list(self.cli.store.get_playlists()["Morning"]), ["1"])
        self.assertIn("Could not play the next track", self.output.getvalue())

    def test_track_change_during_confirmation_does_not_delete_next_song(self):
        playlist = self.start_playlist()
        def confirm(prompt):
            playlist.forward()
            return "y"
        with patch("builtins.input", side_effect=confirm), patch.object(Station, "play"):
            self.cli.delete_from_playlist()
        self.assertEqual(list(self.cli.store.get_playlists()["Morning"]), ["0", "1"])
        self.assertEqual(playlist.now_playing_id, 1)

    def test_repeat_allows_manual_next_and_jump(self):
        playlist = self.start_playlist()
        playlist.toggle_repeat()
        with patch.object(Station, "play"):
            playlist.forward()
            self.assertEqual(playlist.now_playing_id, 1)
            playlist.jump_to(0)
            self.assertEqual(playlist.now_playing_id, 0)
            playlist._end_reached_cb(None)
            self.assertEqual(playlist.now_playing_id, 0)
        self.assertTrue(playlist.repeat)

    def test_shuffle_keeps_current_track_at_head_of_queue(self):
        playlist = self.start_playlist()
        with patch("iheart.stations.playlist.random.shuffle", side_effect=lambda queue: queue.reverse()), \
             patch.object(Station, "play"):
            playlist.toggle_shuffle()
            playlist.forward()
        self.assertEqual(playlist.now_playing_id, 1)

    def test_list_and_jump_use_same_track_numbers(self):
        playlist = self.start_playlist()
        playlist.show_time = Mock()
        with patch.object(self.cli, "get_command", side_effect=["list-playlist-tracks", "exit"]), \
             self.assertRaises(ExitException):
            self.cli.run_cli()
        self.assertIn("0. " + str(playlist.track_list[0]), self.output.getvalue())

    def test_normal_quit_cleans_up_without_debug_traceback(self):
        playlist = self.start_playlist()
        playlist.get_player().stop.reset_mock()
        self.cli._debug = True
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), patch("iheart.__main__.getch", return_value="q"), \
             self.assertRaises(ExitException):
            self.cli.run_cli()
        self.assertEqual(errors.getvalue(), "")
        self.assertIsNone(self.cli.station)
        playlist.get_player().stop.assert_called_once_with()

    def test_stop_clears_pause_before_replaying_same_stream(self):
        player = player_module.VLCPlayer("example")
        player._paused = True
        player.stop()
        self.assertFalse(player.is_paused())

    def test_eof_and_interrupt_end_command_loop(self):
        for key in ("", b"", "\x03", b"\x03", "\x04"):
            with self.subTest(key=key), patch("iheart.__main__.getch", return_value=key):
                self.assertEqual(self.cli.get_command(), "exit")

    @unittest.skipIf(sys.platform == "win32", "POSIX terminal handling")
    def test_redirected_input_exits_at_eof(self):
        with patch("sys.stdin", io.StringIO("p")):
            self.assertEqual(self.cli.get_command(), "pause-play")
            self.assertEqual(self.cli.get_command(), "exit")

    @unittest.skipIf(sys.platform == "win32", "POSIX terminal handling")
    def test_read_failure_restores_terminal_and_preserves_exception(self):
        with patch("sys.stdin") as stdin, patch("termios.tcgetattr", return_value=["saved"]), \
             patch("tty.setraw"), patch("termios.tcsetattr") as restore:
            stdin.read.side_effect = OSError("read failed")
            with self.assertRaisesRegex(OSError, "read failed"):
                getch()
            restore.assert_called_once()


if __name__ == "__main__":
    unittest.main()
