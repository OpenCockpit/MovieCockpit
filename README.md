# MovieCockpit (MVC)

![Screenshot](pic1.jpg)

## Features
- MVC is a movie list plugin for Open Enigma2 settop boxes (OpenViX and compatible distributions).
- MVC implements a permanent sqlite movie cache which allows MVC to display the movie list with all its information without disk access. So, no spinners or delays due to disk spinup.
- MVC imports all movies located in the E2 movie directories, which can be located on multiple physical disks.
- MVC implements exact event start time and duration rather than recording start time and duration which includes margins before and after the event.
- MVC provides various options to configure the skin to your liking.
- MVC provides a smart jump function that conventiently allows to skip advertisements using the bouquet keys by adapting the skip distance automatically.
- The green key skips an ad break in a recording (H.264): the player scans ahead for the logo of the channel (Pluto TV has none: for the end of the differently encoded ads; channels that announce their ad breaks in the stream, like some of Samsung TV, need no logo) and continues where the programme goes on. The green key again within 10 seconds goes back.
- MVC provides a manual/automatic backup function that allows to record movies to an internal disk and then move it to external backup media (USB/NAS).
- MVC uses the plugin MountCockpit that dynamically recognizes and mounts network drives powering on/off.
- MVC supports various sources for "video artwork" especially tailored to tv recordings.
- MVC supports individual covers for movies ```<movie filename>.jpg``` and common covers for all movies in a directory ```<directory>.jpg```.
- MVC supports series folders: recordings will be added to the appropriate folder automagically.
- MVC supports unique sorting by folders.

## Limitations
- Tested on OpenViX and OpenATV with DM900.

## Installation
- https://OpenCockpit.github.io/MovieCockpit

## Wiki
- https://github.com/OpenCockpit/MovieCockpit/wiki
