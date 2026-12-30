# Copyright (C) 2018-2027 by xcentaurix
# License: GNU General Public License v3.0


import os
from enigma import eTimer
from Components.config import config
from Components.Label import Label
from Components.Pixmap import Pixmap
from Components.Sources.COCServiceEvent import COCServiceEvent
from Components.Sources.COCDiskSpace import COCDiskSpace
from Screens.Screen import Screen, ScreenSummary
from Screens.HelpMenu import HelpableScreen
from Screens.MessageBox import MessageBox
from Screens.TimerEdit import TimerEditList
from Screens.VirtualKeyBoard import VirtualKeyBoard
from Tools.BoundFunction import boundFunction
from Plugins.SystemPlugins.MountCockpit.MountCockpit import MountCockpit
from Plugins.SystemPlugins.CacheCockpit.FileManager import FileManager
from Plugins.SystemPlugins.CacheCockpit.Recording import Recording
from .Debug import logger
from .Version import ID
from .__init__ import _
from .CockpitContextMenu import CockpitContextMenu, MENU_FUNCTIONS, MENU_PLUGINS
from .RecordingUtils import isRecording, isRecordingIn, isDownloadRecording, getRecordingsBelow, stopRecording
from .CutList import CutList
from .FileManagerUtils import FILE_OP_DELETE, FILE_OP_MOVE, FILE_OP_COPY, FILE_OP_LOAD, FILE_OP_ERROR_NO_DISKSPACE, FILE_OP_ERROR, FILE_OP_ERROR_RECORDING, FILE_OP_ERROR_INTO_ITSELF
from .FileManagerUtils import FILE_TYPE_DIR, FILE_TYPE_LINK, FILE_IDX_TYPE, FILE_IDX_PATH, FILE_IDX_EXT, FILE_IDX_NAME
from .ServiceUtils import ALL_VIDEO, getService
from .ConfigInit import list_modes, sort_modes
from .MovieInfoEPG import MovieInfoEPG
from .CockpitPlayer import CockpitPlayer
from .MovieList import MovieList
from .SetupScreen import SetupScreen
from .MovieCockpitActions import Actions
from .FileManagerProgress import FileManagerProgress
from .Loading import Loading
from .RecordingInfo import RecordingInfo
from .FileUtils import deleteFile, createDirectory, touchFile
from .PathUtils import getMoveFromTrashcanTarget, isInTrashcan, isInside
from .DelayTimer import DelayTimer
from .PluginUtils import getPlugin, WHERE_MEDIATHEK_SEARCH, WHERE_TMDB_MOVIELIST
from .DirectorySetup import SYSTEM_DIRS, openDirectoryBrowser


RELOAD_BATCH_DELAY = 500    # ms the list waits for the next callback while more file operations are queued
RELOAD_LAST_DELAY = 150     # ms after the last (or only) one: short, but longer than the gap between two callbacks of a batch


class MovieCockpitSummary(ScreenSummary):

    def __init__(self, session, parent):
        logger.info("...")
        ScreenSummary.__init__(self, session, parent=parent)
        self["lcd_pic_loading"] = Pixmap()
        self["background"] = Pixmap()


class MoviePlayer(CockpitPlayer):
    # the player of this plugin; it uses the skin of CockpitPlayer
    skipping_with_keys = False   # inside skipForward/skipBackward: the bouquet keys

    def __init__(self, *args, **kwargs):
        CockpitPlayer.__init__(self, *args, **kwargs)
        # Not a class attribute: Screen.__init__ sets skinName to the name of the class ("MoviePlayer"), which is the
        # name of the stock screen that skins define as well (MaterialSkinCockpit): a skin that has no player_icon,
        # the position and progress widgets of CockpitPlayer, and so on. Like the other players, after the base class.
        self.skinName = "CockpitPlayer"

    def skipForward(self):
        self.skipWithoutInfobar(CockpitPlayer.skipForward)

    def skipBackward(self):
        self.skipWithoutInfobar(CockpitPlayer.skipBackward)

    def skipWithoutInfobar(self, skip):
        # The bouquet keys skip in steps, often several times in a row: the infobar that CockpitSmartSeek.doSkip shows
        # after every seek (showAfterSeek) is in the way then. The other skips (next/previous event, to the start of an
        # event) go through the same doSkip and still show it.
        self.skipping_with_keys = True
        try:
            skip(self)
        finally:
            self.skipping_with_keys = False

    def showAfterSeek(self):
        if not self.skipping_with_keys:
            CockpitPlayer.showAfterSeek(self)


class MovieCockpit(Screen, HelpableScreen, CockpitContextMenu, Actions, CutList):

    def attrgetter(self, default=None):
        attr = self

        def get_any(_self):
            return getattr(MovieCockpit, attr, default)
        return get_any

    def attrsetter(self):
        attr = self

        def set_any(_self, value):
            setattr(MovieCockpit, attr, value)
        return set_any

    color_buttons_level = property(attrgetter(
        '_color_buttons_level', 0), attrsetter('_color_buttons_level'))
    return_path = property(attrgetter('_return_path', ""),
                           attrsetter('_return_path'))
    return_dir = property(attrgetter('_return_dir', ""),
                          attrsetter('_return_dir'))

    def __init__(self, session, infobar_instance):
        self.infobar_instance = infobar_instance
        if os.path.basename(self.return_dir) == ".Trash":
            self.return_dir = os.path.dirname(self.return_dir)
            self.return_path = ""
        logger.info("self.return_dir: %s, self.return_path: %s",
                    self.return_dir, self.return_path)
        self["list"] = self.movie_list = MovieList()

        Screen.__init__(self, session)
        self.skinName = "MovieCockpit"
        HelpableScreen.__init__(self)
        CockpitContextMenu.__init__(self, self, session)
        Actions.__init__(self, self)
        CutList.__init__(self)

        self["actions"] = self.initActions(self)
        self["sort_mode"] = Label()
        self["list_mode"] = Label()
        self.loading = Loading(self, self.summaries)

        self["Service"] = COCServiceEvent(self.movie_list)
        self["DiskSpace"] = COCDiskSpace(self)

        self.last_service = None
        self.delay_timer = eTimer()
        self.delay_timer.callback.append(self.updateInfoDelayed)
        self.reload_list_timer = eTimer()
        self.reload_list_timer.callback.append(self.fileOpsFinished)
        self.file_op_nospace = []   # what a file operation could not do, collected until the batch is over: one message, not one per file
        self.file_op_failed = []
        self.file_op_recording = []
        self.file_op_itself = []
        self.closed = False     # set by exit(): file jobs still call back (execFileOpCallback) after the screen is gone

        self.tmdb_plugin = getPlugin(WHERE_TMDB_MOVIELIST)
        self.mediathek_plugin = getPlugin(WHERE_MEDIATHEK_SEARCH)

        self.onShow.append(self.onDialogShow)
        self.onHide.append(self.onDialogHide)
        self.movie_list.onSelectionChanged.append(self.selectionChanged)
        self.updateTitle()

    def onDialogShow(self):
        logger.info("self.return_path: %s", self.return_path)
        if self.last_service is None:
            # The service as it was played (the one of the bouquet), not the reference the service was rewritten to for the
            # player (a stream plugin's local proxy address): playing that one again leaves the EPG without a row for it.
            self.last_service = self.session.nav.getCurrentlyPlayingServiceOrGroup()
        logger.info("self.last_service: %s",
                    self.last_service.toString() if self.last_service else None)
        self.loading.start()
        FileManager.getInstance(ID).onDatabaseLoaded(self.loadList)
        FileManager.getInstance(ID).onDatabaseChanged(self.loadList)
        if hasattr(self.infobar_instance, "on_timeshift_recording_change"):
            self.infobar_instance.on_timeshift_recording_change.append(
                self.loadList)

    def loadList(self):
        logger.info("return_dir: %s, return_path: %s",
                    self.return_dir, self.return_path)
        if self.isClosed():
            logger.debug("screen already closed, skipping reload")
            return
        self.loading.stop()
        if not self.movie_list.file_list:
            logger.debug("file_list is empty")
            # first load after the plugin was opened: start at home, or - if the user wants the last directory - only
            # when there is none or it is not reachable any more
            if (config.plugins.moviecockpit.list_start_home.value or not self.return_dir
                    or not MountCockpit.getInstance().getMountPoint(ID, self.return_dir)):
                self.return_dir = MountCockpit.getInstance().getHomeDir(ID)
                self.return_path = ""
        logger.debug("return_dir: %s, return_path: %s",
                     self.return_dir, self.return_path)
        self.movie_list.loadList(self.return_dir, self.return_path)
        self.setTrashcanActions(self, self.movie_list.getListDir())
        self.updateInfo()
        return

    def onDialogHide(self):
        logger.info("self.return_path: %s", self.return_path)
        FileManager.getInstance(ID).onDatabaseLoaded()
        FileManager.getInstance(ID).onDatabaseChanged()
        if hasattr(self.infobar_instance, "on_timeshift_recording_change"):
            if self.loadList in self.infobar_instance.on_timeshift_recording_change:
                self.infobar_instance.on_timeshift_recording_change.remove(
                    self.loadList)

    def createSummary(self):
        return MovieCockpitSummary

    def isClosed(self):
        """The screen is gone: exit() set closed, or the session closed it, whose doClose() sets every attribute to None -
        closed too, which is false (a file job that called back after that found the timer None)."""
        return self.closed is not False

    def exit(self, reload_moviecockpit=False):
        logger.info("reload_moviecockpit: %s", reload_moviecockpit)
        self.closed = True
        self.delay_timer.stop()
        self.reload_list_timer.stop()
        self.close(self.session, reload_moviecockpit)

    def goUp(self):
        current_dir = self.movie_list.getListDir()
        bookmarks = MountCockpit.getInstance().getMountedBookmarks(ID)
        if current_dir not in bookmarks:
            target_dir = os.path.dirname(current_dir)
            self.changeDir(target_dir, current_dir)
        else:
            self.goHome()

    def goHome(self):
        self.changeDir(MountCockpit.getInstance().getHomeDir(ID))

    def openTimerList(self):
        self.session.open(TimerEditList)

    def toggleDateMount(self):
        config.plugins.moviecockpit.list_show_mount_points.value = not config.plugins.moviecockpit.list_show_mount_points.value
        config.plugins.moviecockpit.list_show_mount_points.save()
        self.movie_list.invalidateList()

    def showMovieInfoEPG(self):
        afile = self.movie_list.getCurrentSelection()
        if afile and (afile[FILE_IDX_EXT] in ALL_VIDEO or afile[FILE_IDX_TYPE] == FILE_TYPE_DIR):
            service = getService(afile[FILE_IDX_PATH], afile[FILE_IDX_NAME])
            self.session.openWithCallback(self.showMovieInfoEPGCallback, MovieInfoEPG,
                                          afile[FILE_IDX_NAME], service, self.movie_list, self.tmdb_plugin, self.mediathek_plugin)
        else:
            self.session.open(
                MessageBox,
                _("No event info available"),
                MessageBox.TYPE_INFO
            )

    def showMovieInfoEPGCallback(self, result=""):
        logger.info("result: %s", result)
        if result == "tmdb":
            self.showMovieInfoTMDB()
        elif result == "mediathek":
            self.showMediathekDownloads()

    def showMediathekDownloads(self):
        afile = self.movie_list.getCurrentSelection()
        if afile and self.mediathek_plugin:
            self.mediathek_plugin(self.session, afile[FILE_IDX_NAME])

    def showMovieInfoTMDB(self):
        path = name = ""
        afile = self.movie_list.getCurrentSelection()
        if afile:
            if afile[FILE_IDX_EXT] in ALL_VIDEO:
                path = afile[FILE_IDX_PATH]
                name = afile[FILE_IDX_NAME]
            if afile[FILE_IDX_TYPE] == FILE_TYPE_DIR and afile[FILE_IDX_NAME] != "..":
                path = afile[FILE_IDX_PATH]
                name = afile[FILE_IDX_NAME]
            if path and name and self.tmdb_plugin:
                service = getService(path, name)
                self.tmdb_plugin(self.session, service,
                                 callback=self.showMovieInfoTMDBCallback)

    def showMovieInfoTMDBCallback(self, reload_file):
        logger.info("reload_file: %s", reload_file)
        if reload_file:
            afile = self.movie_list.getCurrentSelection()
            if afile:
                FileManager.getInstance(ID).loadDatabaseFile(
                    afile[FILE_IDX_PATH])

    def showRecordingInfo(self):
        afile = self.movie_list.getCurrentSelection()
        if afile:
            self.session.open(RecordingInfo, afile)

    def changeDir(self, target_dir, target_path=""):
        logger.debug("target_dir: %s, target_path: %s",
                     target_dir, target_path)
        if not target_path:
            target_path = target_dir
        if target_dir:
            if os.path.basename(target_dir) == "..":
                target_dir = os.path.abspath(target_dir)
                target_path = os.path.dirname(target_path)
            self.movie_list.loadList(target_dir, target_path)
            self.setTrashcanActions(self, target_dir)

    def openBookmarks(self):
        self.selectDirectory(
            self.openBookmarksCallback,
            _("Bookmarks")
        )

    def openBookmarksCallback(self, path, _selection_list=None):
        logger.debug("path: %s", path)
        bookmarks = []
        for bookmark in config.plugins.moviecockpit.bookmarks.value:
            bookmarks.append(os.path.normpath(bookmark))
        config.plugins.moviecockpit.bookmarks.value = bookmarks[:]
        config.plugins.moviecockpit.bookmarks.save()
        MountCockpit.getInstance().registerBookmarks(
            ID, config.plugins.moviecockpit.bookmarks.value)
        if not MountCockpit.getInstance().getBookmark(ID, self.return_dir):
            self.return_dir = MountCockpit.getInstance().getHomeDir(ID)
        self.movie_list.loadList(self.return_dir, self.return_path)

    def toggleSelection(self):
        self.movie_list.toggleSelection()

    def updateInfo(self):
        logger.debug("...")
        self.delay_timer.stop()
        self["Service"].newService(None)
        self.updateListModeDisplay()  # for an empty list as well: another mode may be the reason
        if self.movie_list.file_list:
            self.updateTitle()
            self.updateSortModeDisplay()
            self.delay_timer.start(
                int(config.plugins.moviecockpit.movie_description_delay.value), True)

    def updateInfoDelayed(self):
        logger.debug("...")
        afile = self.movie_list.getCurrentSelection()
        if afile:
            path = afile[FILE_IDX_PATH]
            name = afile[FILE_IDX_NAME]
            service = getService(path, name)
            self["Service"].newService(service)

    def updateTitle(self):
        title = "MovieCockpit"
        current_dir = self.movie_list.getCurrentDir()
        if current_dir:
            title_dir = ""
            title += " - "
            if isInTrashcan(current_dir):
                title += _(".Trash")
            else:
                title += _("Videos")
            bookmarks = MountCockpit.getInstance().getMountedBookmarks(ID)
            for bookmark in bookmarks:
                if isInside(current_dir, bookmark):
                    title_dir = current_dir[len(bookmark) + 1:]
                    if title_dir == ".Trash" or title_dir.startswith(".Trash/"):
                        title_dir = title_dir[len(".Trash") + 1:]
                    break
            if title_dir:
                title += " - " + title_dir
        self.setTitle(title)

    def updateSortModeDisplay(self):
        logger.info("...")
        sort_mode = self.movie_list.getSortMode(self.return_dir)
        self["sort_mode"].setText(sort_modes[sort_mode][1])

    def updateListModeDisplay(self):
        self["list_mode"].setText(list_modes.get(self.movie_list.list_content, ""))

    def toggleSortMode(self):
        self.movie_list.toggleSortMode(self.return_dir)
        self.movie_list.loadList(self.return_dir, self.return_path)

    def toggleSortOrder(self):
        self.movie_list.toggleSortOrder(self.return_dir)
        self.movie_list.loadList(self.return_dir, self.return_path)

    def resetProgress(self):
        selection_list = self.getSelectionList()
        for path in selection_list:
            self.updateCutList(path, last=0)
        self.movie_list.loadList(self.return_dir, self.return_path)

    def selectAll(self):
        self.movie_list.selectAll()

    def unselectAll(self):
        self.movie_list.unselectAll()

    def getSelectionList(self):
        logger.info("...")
        selection_list = self.movie_list.getSelectionList()
        if len(selection_list) == 1 and self.movie_list.file_list:
            index = self.movie_list.getIndex()
            if not isRecording(selection_list[0]):
                if index < len(self.movie_list.file_list) - 1:
                    index += 1
                else:
                    index = 0
            afile = self.movie_list.file_list[index]
            if afile:
                self.return_path = afile[FILE_IDX_PATH]
                self.return_dir = self.movie_list.getListDir()
        return selection_list

    def selectionChanged(self):
        afile = self.movie_list.getCurrentSelection()
        if afile:
            self.return_path = afile[FILE_IDX_PATH]
            self.return_dir = self.movie_list.getListDir()
        logger.debug("self.return_dir: %s, self.return_path: %s",
                     self.return_dir, self.return_path)
        self.updateInfo()

    def selectedEntry(self):
        afile = self.movie_list.getCurrentSelection()
        if afile:
            path = afile[FILE_IDX_PATH]
            if path not in FileManager.getInstance(ID).getLockList():
                if afile[FILE_IDX_TYPE] in [FILE_TYPE_DIR, FILE_TYPE_LINK]:
                    self.changeDir(path)
                else:
                    self.openPlayer(path, afile)
            else:
                self.showFileManagerProgress()

    def openPlayer(self, path, afile):
        logger.info("path: %s", path)
        if os.path.exists(path):
            Recording.getInstance().addBlock(path)
            service = getService(afile[FILE_IDX_PATH], afile[FILE_IDX_NAME])
            self.session.openWithCallback(boundFunction(self.openPlayerCallback, path), MoviePlayer,
                                          service, config.plugins.moviecockpit, self.showMovieInfoEPG, False, 0, None, self.movie_list)
        else:
            self.session.open(
                MessageBox,
                _("Video file does not exist") + "\n" + path,
                MessageBox.TYPE_ERROR,
                10
            )

    def openPlayerCallback(self, path):
        logger.info("...")
        if self.last_service:
            logger.info("restoring last service: %s", self.last_service.toString())
            self.session.nav.playService(self.last_service)
        Recording.getInstance().removeBlock(path)
        adir = os.path.dirname(path)
        if adir not in MountCockpit.getInstance().getMountedBookmarks(ID):
            touchFile(adir)
            FileManager.getInstance(ID).loadDatabaseFile(adir)
        # no loadList() here: the list is shown again before this callback, and onDialogShow() reloads it (onDatabaseLoaded)

    def openContextMenu(self):
        self.menu(
            MENU_FUNCTIONS,
            self.movie_list.getListDir(),
            None
        )

    def openPluginsMenu(self):
        # the selected entry; none in an empty folder (getFile() is [] for a path that is not in the list): the menu without a service
        afile = self.movie_list.getCurrentSelection()
        service = getService(afile[FILE_IDX_PATH], afile[FILE_IDX_NAME]) if afile else None
        self.menu(
            MENU_PLUGINS,
            self.movie_list.getListDir(),
            service
        )

    def openSetupScreen(self):
        self.session.openWithCallback(
            self.openSetupScreenCallback, SetupScreen)

    def openSetupScreenCallback(self, reload_moviecockpit=False):
        logger.debug("reload_moviecockpit: %s", reload_moviecockpit)
        if reload_moviecockpit:
            self.exit(True)

    def moveToSeriesDir(self):
        selection_list = self.getSelectionList()
        for path in selection_list:
            Recording.getInstance().moveToSeriesDir(path)

    def createSeriesDir(self):
        dirname = ""
        afile = self.movie_list.getCurrentSelection()
        if afile:
            name = afile[FILE_IDX_NAME]
            dirname = Recording.getInstance().getSeriesDir(name)
        self.session.openWithCallback(self.createDir, VirtualKeyBoard, title=(
            _("Enter directory name:")), text=dirname)

    def createDir(self, dirname):
        logger.info("dirname: %s, return_path: %s", dirname, self.return_path)
        # in the folder of the selected entry, or in the one shown when nothing is selected (empty folder): not relative to the working directory
        parent_dir = os.path.dirname(self.return_path) if self.return_path else self.movie_list.getListDir()
        if dirname and parent_dir:
            adir = os.path.join(parent_dir, dirname)
            logger.debug("adir: %s", adir)
            createDirectory(adir)
            FileManager.getInstance(ID).loadDatabaseFile(adir)
            self.movie_list.updateSortMode(adir, "1")

    def reloadCache(self):
        self.session.openWithCallback(
            self.reloadCacheResponse,
            MessageBox,
            _("Do you really want to reload the SQL cache?"),
            MessageBox.TYPE_YESNO
        )

    def reloadCacheResponse(self, response):
        if response:
            FileManager.getInstance(ID).loadDatabase()
            self.session.open(FileManagerProgress, FILE_OP_LOAD)

    def selectDirectory(self, callback, title):
        logger.debug("bookmarks: %s", config.plugins.moviecockpit.bookmarks.value)
        openDirectoryBrowser(self.session, callback, title, current=MountCockpit.getInstance().getHomeDir(ID), bookmarks=config.plugins.moviecockpit.bookmarks,
                             inhibitDirs=SYSTEM_DIRS)

    def stopRecordings(self):
        logger.info("...")
        self.file_ops_list = []
        self.file_delete_list = []
        self.recordings_to_stop = []
        selection_list = self.getSelectionList()
        for path in selection_list:
            if isRecording(path):
                self.recordings_to_stop.append(path)
        if self.recordings_to_stop:
            self.stopRecordingsQuery(delete=False)

    def stopRecordingsResponse(self, delete, response):
        logger.info("response: %s, delete: %s", response, delete)
        if response:
            for path in self.recordings_to_stop:
                Recording.getInstance().addBlock(path)
                stopRecording(path, delete)
                Recording.getInstance().removeBlock(path)
            # the recorder writes .meta, .eit and .ap when it ends: what is deleted or moved must wait for that (it left them behind)
            self.waitForRecordingsToEnd(self.recordings_to_stop, self.recordingsStopped)

    def waitForRecordingsToEnd(self, paths, callback, tries=40):
        """callback() when none of the recordings runs any more, or after 20 s (the file manager does not touch a recording that runs).
        Not when the screen has been closed meanwhile: there is nothing left to do it with."""
        if self.isClosed():
            logger.debug("screen already closed, skipping: %s", paths)
            return
        if tries > 0 and any(isRecording(path) for path in paths):
            DelayTimer(500, self.waitForRecordingsToEnd, paths, callback, tries - 1)
            return
        callback()

    def recordingsStopped(self):
        """On with the deletion. A cancelled download may have removed its file itself: there is nothing to delete of it any more, and the
        list still shows it."""
        gone = [path for path in self.recordings_to_stop if not os.path.exists(path)]
        if gone:
            logger.debug("removed with their download: %s", gone)
            self.file_ops_list[:] = [file_op for file_op in self.file_ops_list if file_op[1] not in gone]
            self.movie_list.loadList(self.return_dir, self.return_path)
        self.deleteMoviesQuery()

    def stopRecordingsQuery(self, delete=True):
        # a download is not a recording of a channel: it is cancelled, and the question says so
        downloads = [path for path in self.recordings_to_stop if isDownloadRecording(path)]
        recordings = [path for path in self.recordings_to_stop if path not in downloads]
        questions = []
        if recordings:
            questions.append(_("Stop recording(s)") + "?\n" + self.createMovieList(recordings))
        if downloads:
            questions.append(_("Cancel download(s)") + "?\n" + self.createMovieList(downloads))
        self.session.openWithCallback(
            boundFunction(self.stopRecordingsResponse, delete),
            MessageBox,
            "\n\n".join(questions),
            MessageBox.TYPE_YESNO
        )

    def createMovieList(self, file_list):
        file_names = ""
        movies = len(file_list)
        for i, file_name in enumerate(file_list):
            if i >= 5 and movies > 5:  # only show first 5 entries in file_list
                file_names += "\n..."
                break
            file_names += "\n" + file_name
        return file_names

    def deleteCover(self):
        logger.info("...")
        selection_list = self.getSelectionList()
        for path in selection_list:
            all_paths = MountCockpit.getInstance().getVirtualDirs(ID, [path])
            for apath in all_paths:
                afile = self.movie_list.getFile(apath)
                if afile:
                    if afile[FILE_IDX_TYPE] == FILE_TYPE_DIR:
                        cover_path = os.path.normpath(apath) + ".jpg"
                    else:
                        cover_path = os.path.splitext(apath)[0] + ".jpg"
                    deleteFile(cover_path)
                    FileManager.getInstance(ID).delete(
                        "table2", os.path.basename(apath))
        self.movie_list.loadList(self.return_dir, self.return_path)

    def deleteMovies(self):
        logger.info("...")
        self.file_ops_list = []
        self.file_delete_list = []
        self.recordings_to_stop = []
        selection_list = self.getSelectionList()
        for path in selection_list:
            logger.debug("path: %s", path)
            if os.path.basename(path) != ".Trash" and not path.endswith(".."):
                self.file_ops_list.append((FILE_OP_DELETE, path, None))
                if isInTrashcan(path):
                    file_name = os.path.splitext(os.path.basename(path))[0]
                    if file_name not in self.file_delete_list:
                        self.file_delete_list.append(file_name)
                if isRecording(path):
                    self.recordings_to_stop.append(path)
                else:       # a folder with a recording that runs: the recording is what is stopped
                    for recording in getRecordingsBelow(path):
                        if recording not in self.recordings_to_stop:
                            self.recordings_to_stop.append(recording)

        if self.recordings_to_stop:
            self.stopRecordingsQuery()
        else:
            self.deleteMoviesQuery()

    def deleteMoviesQuery(self):
        if self.file_delete_list:
            file_names = self.createMovieList(self.file_delete_list)
            msg = _(
                "Permanently delete the selected video file(s) or dir(s)") + "?\n" + file_names
            self.session.openWithCallback(
                self.deleteMoviesResponse,
                MessageBox,
                msg,
                MessageBox.TYPE_YESNO
            )
        else:
            self.deleteMoviesResponse(True)

    def deleteMoviesResponse(self, response):
        logger.debug("response: %s", response)
        if response and self.file_ops_list:
            self.execFileOps(self.file_ops_list)
        else:
            self.movie_list.unselectAll()

    def restoreMovies(self):
        logger.info("...")
        file_ops_list = []
        selection_list = self.getSelectionList()
        for path in selection_list:
            if not path.endswith("..") and os.path.basename(path) != ".Trash" and not isRecording(path):
                target_dir = getMoveFromTrashcanTarget(path)
                file_ops_list.append((FILE_OP_MOVE, path, target_dir))
        self.execFileOps(file_ops_list)

    def moveMovies(self):
        logger.info("...")
        selection_list = self.getSelectionList()
        if selection_list:
            self.selectDirectory(
                boundFunction(self.selectedTargetDir,
                              FILE_OP_MOVE, selection_list),
                _("Move file(s)")
            )

    def copyMovies(self):
        logger.info("...")
        selection_list = self.getSelectionList()
        if selection_list:
            self.selectDirectory(
                boundFunction(self.selectedTargetDir,
                              FILE_OP_COPY, selection_list),
                _("Copy file(s)"),
            )

    def selectedTargetDir(self, file_op, selection_list, target_dir):
        logger.debug("file_op: %s, target_dir: %s", file_op, target_dir)
        if target_dir:
            if not MountCockpit.getInstance().getMountPoint(ID, target_dir):
                self.session.open(
                    MessageBox,
                    target_dir + " " + _("is not mounted"),
                    MessageBox.TYPE_ERROR
                )
            else:
                active_recordings_list = []
                file_ops_list = []
                for path in selection_list:
                    if os.path.basename(path) != ".Trash" and not path.endswith(".."):
                        if not isRecordingIn(path):
                            file_ops_list.append(
                                (file_op, path, os.path.normpath(target_dir)))
                        else:
                            active_recordings_list.append(path)
                self.execFileOps(file_ops_list)

                if active_recordings_list:
                    file_names = self.createMovieList(active_recordings_list)
                    msg = _("Can't move recordings") + "\n" + file_names if file_op == FILE_OP_MOVE else _(
                        "Can't copy recordings") + "\n" + file_names
                    self.session.open(
                        MessageBox,
                        msg,
                        MessageBox.TYPE_INFO
                    )

    def archiveFiles(self):
        archive_source_dir = config.plugins.moviecockpit.archive_source_dir.value
        archive_target_dir = config.plugins.moviecockpit.archive_target_dir.value
        logger.debug("archive_source_dir: %s, archive_target_dir: %s",
                     archive_source_dir, archive_target_dir)
        if os.path.exists(archive_source_dir) and os.path.exists(archive_target_dir):
            FileManager.getInstance(ID).archive(
                callback=self.execFileOpCallback)
            self.showQueuedFileOps()
            self.showFileManagerProgress()
        else:
            self.session.open(
                MessageBox,
                _("Archive source and/or target directory does not exist, please configure directories in setup."),
                MessageBox.TYPE_INFO
            )

    def openTrashcan(self):
        self.changeDir(MountCockpit.getInstance().getHomeDir(ID) + "/.Trash")

    def emptyTrashcan(self):
        self.session.openWithCallback(
            self.emptyTrashcanResponse,
            MessageBox,
            _("Permanently delete all files in trashcan?"),
            MessageBox.TYPE_YESNO
        )

    def emptyTrashcanResponse(self, response):
        if response:
            FileManager.getInstance(ID).purgeTrashcan(
                0, self.execFileOpCallback)
            self.showQueuedFileOps()

    def removeCutListMarkers(self):
        logger.info("...")
        selection_list = self.getSelectionList()
        for path in selection_list:
            self.removeCutListMarks(path)
        self.movie_list.loadList(self.return_dir, self.return_path)

    def execFileOps(self, file_ops_list):
        logger.info("file_ops_list: %s", file_ops_list)
        for file_op, path, target_dir in file_ops_list:
            FileManager.getInstance(ID).execFileOp(
                file_op, path, target_dir, self.execFileOpCallback)
        self.showQueuedFileOps()

    def showQueuedFileOps(self):
        """The files that just got a job are shown with it at once, and are no longer selected: the list reads the jobs
        (getLockList) only when it is built, and a job that is queued behind a running one gets no callback until it has run."""
        if not self.isClosed():
            self.movie_list.unselectAll()
            self.movie_list.invalidateList()

    def execFileOpCallback(self, file_op, path, target_dir, error):
        logger.info("file_op: %s, path: %s, target_dir: %s, error: %s, self.return_path: %s",
                    file_op, path, target_dir, error, self.return_path)
        if self.isClosed():
            logger.debug("screen already closed, skipping callback")
            return
        # execFileOps() fires this callback once per file, and loadList()
        # rebuilds date/progress/picon for the *entire* current folder - for
        # a multi-file operation that means one full, synchronous rebuild
        # per file instead of once for the whole batch, which can block the
        # main thread for seconds on a large folder (observed triggering
        # Enigma2's own "main thread busy" spinner). Debounce it: reset a
        # short one-shot timer on every callback, so the actual reload only
        # runs once no further callback has arrived within the window.
        # The long window is for a batch: while more file jobs are queued, the next callback is on its way. The last one (and a
        # single file) reloads soon: 500 ms was what a single delete waited for after it had been done.
        queued = FileManager.getInstance(ID).getJobsProgress()[0]
        self.reload_list_timer.stop()
        self.reload_list_timer.start(RELOAD_BATCH_DELAY if queued else RELOAD_LAST_DELAY, True)
        if error == FILE_OP_ERROR_NO_DISKSPACE:
            self.file_op_nospace.append(path)
        elif error == FILE_OP_ERROR_INTO_ITSELF:
            self.file_op_itself.append(path)
        elif error == FILE_OP_ERROR_RECORDING:
            self.file_op_recording.append(path)
        elif error == FILE_OP_ERROR:
            self.file_op_failed.append(path)    # the source is as it was (CacheCockpit does not remove it after a failed copy)

    def fileOpsFinished(self):
        """After the last callback of a batch (RELOAD_LAST_DELAY): the list is read again, and what did not work is told once (a MessageBox for every file
        of a batch of twenty hid the list and each other)."""
        self.loadList()
        nospace, failed, recording = self.file_op_nospace, self.file_op_failed, self.file_op_recording
        itself = self.file_op_itself
        self.file_op_nospace, self.file_op_failed, self.file_op_recording, self.file_op_itself = [], [], [], []
        if itself:
            self.session.open(
                MessageBox,
                _("A folder cannot be moved or copied into itself") + ":" + self.createMovieList(itself),
                MessageBox.TYPE_INFO,
                10
            )
        if recording:
            self.session.open(
                MessageBox,
                _("A recording is running in it, nothing was changed") + ":" + self.createMovieList(recording),
                MessageBox.TYPE_INFO,
                10
            )
        if nospace:
            self.session.open(
                MessageBox,
                _("Not enough space in target directory for video file") + ":" + self.createMovieList(nospace),
                MessageBox.TYPE_ERROR,
                10
            )
        if failed:
            self.session.open(
                MessageBox,
                _("The file operation failed, the files are unchanged") + ":" + self.createMovieList(failed),
                MessageBox.TYPE_ERROR,
                10
            )

    def showFileManagerProgress(self):
        self.session.open(FileManagerProgress)

    def getBookmarksSpaceInfo(self):
        return MountCockpit.getInstance().getBookmarksSpaceInfo(ID)
