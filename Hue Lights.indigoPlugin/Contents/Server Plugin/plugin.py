#! /usr/local/bin/python
# -*- coding: utf-8 -*-
####################
# Some code borrowed from the "Hue.indigoPlugin" (Hue Lighting Control) plugin
#   originally developed by Alistair Galbraith (alistairg on GitHub,
#   https://github.com/alistairg ).
#
#   His comment:
#   "This is UNSUPPORTED, AS-IS, open source code - do with it as you wish. Don't
#   blame me if it breaks! :)"
#
# His code base was forked on Gitbridge and completely rewritten by Nathan Sheldon
#   (nathan@nathansheldon.com)
#   http://www.nathansheldon.com/files/Hue-Lights-Plugin.php
#   All modifications are open source.
#
#	Version 1.8.8
#
#	See the "changelog.txt" file in the Contents folder of this plugin
#	file for a complete version change history.
#
# taken over by Karl Wachs
# since v 1.8.1
# see file version_history.txt for detailed changes.
# since v 2022.x.y requires py3 and api>=3.0.
#
#
################################################################################

import os
import sys
import pwd
import logging
import time
import datetime
import inspect
import traceback
import platform
import copy
import threading
import codecs
import requests
import socket
import queue
import math


requests.adapters.DEFAULT_RETRIES = 3
kTimeout = 4		# seconds

from colormath.color_objects import RGBColor, xyYColor, HSVColor
from math import ceil, floor, pow


from colormath.rgbTOxy import Converter
from colormath.rgbTOxy import GamutA
from colormath.rgbTOxy import GamutB
from colormath.rgbTOxy import GamutC
from colormath.add_rgb_temp_to_rgb import calculate_total_rgb

import json
import statsSqlIgnore	# option: statistics states into the SQL logger or not
import deviceTags	# Indigo 2026.1 device tags: every device of the plugin gets the tag of the plugin, color from the plugin config

from supportedDevices import *

logging.getLogger('requests').setLevel(logging.WARNING)

_debugAreas = ['Init','Loop','EditSetup','ReadFromBridge','SendCommandsToBridge','UpdateIndigoDevices','FindHueBridge','Special','WriteData','EventApi','Starting','all','PrintStats','CalculateGroupColor']

_hueV1Types 			= ['lights', 'sensors', 'groups']
_indigoDevIdtoV1Types 	= [['bulbId','lights'], ['sensorId','sensors'], ['groupId','groups']]
_mapHueV1toIndigoIdType = {'lights':'bulbId', 'sensors':'sensorId', 'groups':'groupId' }
_mapServiceTypetoV1Type = {'light':'lights', 'button':'sensors', 'relative_rotary':'sensors', 'device_power':'sensors', 'grouped_light':'groups', 'group': 'groups', 'scene': 'groups', 'zone': 'groups', 'motion': 'sensors', 'temperature': 'sensors', 'light_level':'sensors'}
_notAccptedEventTypes 	= list()
##																																		 10 bins secs 0-20, 20-40,  ... >200
_emptyBytesSend					= {"types":dict(), "eventFreqBinWidth":20, "eventFreqBins":10, "eventFreqBinWidth5":4, "eventFreqBins5":5, "events": {"id":0,"idL":0,"data":0,"dataL":0,"upd":0,"updL":0,"other":0,"otherL":0}}
_emptyBytesSend["eventFreq"]  	= [0] * _emptyBytesSend["eventFreqBins"]
_emptyBytesSend["eventFreq5"] 	= [0] * _emptyBytesSend["eventFreqBins5"]
##                                send packets /bytes  rec pks /bytes  
_emptyBytesSendType				= {"send":0, "sendL": 0, "rec": 0, "recL": 0}

_serviceTypesToIndigoClass = {'button':'sensor', 'temperature':'sensor', 'light':'bulb', 'relative_rotary':'sensor', 'device_power':'sensor', 'motion':'sensor', 'light_level':'sensor'}
_defaultDateStampFormat = '%Y-%m-%d %H:%M:%S'

# new plugin prefs props has to be set here
kDefaultPluginPrefs = {
				'hubNumber':							'0',
				'gwAction':								'keep',
				'selecthubNumber':						'0',
				'ipvisible':							False,
				'timeScaleFactor':						'10',
				'timeScaleFactorAPIV2':					'119',
				'sendDeviceUpdatesTo':					'20',
				'onBrightnessMode':						'default',	# on ON command: 'default' = use each light's Default Brightness, 'last' = restore last brightness
				'defaultBrightnessGlobal':				'80',		# plugin-wide Default Brightness (%) used when a light in 'default' mode uses the plugin default (defaultBrightnessSource='plugin')
				'iconStyle':							'default',	# plugin-wide device-icon style: 'default' (by device type), 'greenOnRedOff', 'redOnGreenOff'
				'autoCreatedNewDevices':				True,
				'rgbmaxIndigo':							'100',
				'folderNameForNewDevices':				'Hue New Devices',
				'sensorPrefix':							'sensor',
				'switchPrefix':							'switch',
				'lightPrefix':							'light',
				'groupPrefix':							'group',
				'NumberOfSecondsEventRestart':			10,		# main: keepalive-based fast restart threshold (5-90s)
				'NumberOfSecondsEventWoMessage':		120,	# fallback: no-message watchdog threshold (100-200s)
				'showLoginTest':						False,
				'debugInit':							False,
				'debugLoop':							False,
				'debugEditSetup':						False,
				'debugReadFromBridge':					False,
				'debugSendCommandsToBridge':			False,
				'debugUpdateIndigoDevices':				False,
				'debugFindHueBridge':					False,
				'debugEventApi':						False,
				'debugWriteData':						False,
				'debugSpecial':							False,
				'debugPrintStats':						False,
				'debugall':								False,
				'debugStarting':						False,
				'debugCalculateGroupColor':				False,
				'searchForStringinFindHueBridge':		'Hue Bridge',
				'logAnyChanges':						'leaveToDevice' # can be leaveToDevice / no / yes
				}
minMaxEventRecovery = {
					"NumberOfSecondsEventRestart":[5,40],
					"NumberOfSecondsEventWoMessage":[100,200]
					}
# Assumed Hue eventstream replay-buffer window (seconds). A reconnect gap SHORTER than this is fully
# recoverable via Last-Event-ID (the bridge replays everything) -> logged at level 10. A gap LONGER than
# this may have out-aged the buffer, so some events during the gap could be lost/unrecoverable -> level 20.
# This is a conservative estimate (observed recycles are ~40s and always fully replay); adjust if needed.
kEventReplayWindowSecs = 300
kmaxHueItems = {'lights':200, 'sensors':200, 'groups':200, 'scenes':400, 'rules':200, 'schedules':200, 'resourcelinks':200}
kHueBridges 	= 5
kPossibleHubVersions = ['1','2']
kPossibleAPIVersions = ['1','2']

# ---- daily min/max/average and change/trend tracking for numeric sensor states ----
# (same scheme as the homematic / piBeacon / uniFiAP plugins)
# per deviceTypeId: the base states that can carry the derived states below
K_MINMAX_TRACKED = {
	"hueMotionTemperatureSensor": ("temperatureC", "temperatureF"),
	"hueMotionLightSensor":       ("luminance",),
}
K_MINMAX_ALLKEYS = set()
for _states in K_MINMAX_TRACKED.values():
	K_MINMAX_ALLKEYS.update(_states)

# derived-state suffix groups; two INDEPENDENT groups, each owned by its own checkbox in device config:
#   "minMaxEnable_<state>"  -> Min/Max Today/Yesterday + ..At timestamps + Ave + Measurements
#   "enableChanges_<state>" -> ChangeMinutes../ChangeHours.. and the Trend derived from them
K_MINMAX_SUFFIXES = (
	("_MinToday","n"), ("_MinTodayAt","s"), ("_MaxToday","n"), ("_MaxTodayAt","s"),
	("_MinYesterday","n"), ("_MinYesterdayAt","s"), ("_MaxYesterday","n"), ("_MaxYesterdayAt","s"),
	("_AveToday","n"), ("_AveYesterday","n"), ("_MeasurementsToday","i"), ("_MeasurementsYesterday","i"),
)
K_CHANGES_SUFFIXES = (
	("_ChangeMinutes10","n"), ("_ChangeMinutes20","n"), ("_ChangeHours01","n"), ("_ChangeHours02","n"),
	("_ChangeHours06","n"), ("_ChangeHours12","n"), ("_ChangeHours24","n"), ("_Trend","s"),
)

def _minMaxConfigFieldsXml(typeId):
	"""ConfigUI <Field> block for one device type: per tracked state the two checkboxes
	(min/max/average + change/trend) and the trend menus bound to the changes checkbox."""
	if typeId not in K_MINMAX_TRACKED: return ""
	out = '<Field id="hue-sep-minmax" type="separator"/>'
	for st in K_MINMAX_TRACKED[typeId]:
		out += '<Field id="minMaxEnable_'+st+'" type="checkbox" defaultValue="false"><Label>Enable '+st+' min/max/average states</Label></Field>'
		out += '<Field id="ignoreZerominMaxEnable_'+st+'" type="checkbox" defaultValue="false" visibleBindingId="minMaxEnable_'+st+'" visibleBindingValue="true"><Label> ... ignore 0</Label></Field>'
		out += '<Field id="enableChanges_'+st+'" type="checkbox" defaultValue="false"><Label>Enable '+st+' change/trend states</Label></Field>'
		out += '<Field id="trendTimeDeltaMin_'+st+'" type="menu" defaultValue="600" visibleBindingId="enableChanges_'+st+'" visibleBindingValue="true"><Label> ... trend min delta time:</Label>'
		out += '<List>'
		out += '<Option value="300"   > 5 minutes</Option>'
		out += '<Option value="600"   > 10 minutes</Option>'
		out += '<Option value="1200"  > 20 minutes</Option>'
		out += '<Option value="3600"  > 1 hour</Option>'
		out += '<Option value="7200"  > 2 hour</Option>'
		out += '<Option value="21600" > 6 hour</Option>'
		out += '<Option value="43200" > 12 hour</Option>'
		out += '<Option value="86400" > 24 hour</Option>'
		out += '</List></Field>'
		out += '<Field id="trendDelta_'+st+'" type="menu" defaultValue="100" visibleBindingId="enableChanges_'+st+'" visibleBindingValue="true"><Label> ... trend min delta value:</Label>'
		out += '<List>'
		out += '<Option value="10"    > 0.1  %</Option>'
		out += '<Option value="25"    > 0.25 %</Option>'
		out += '<Option value="50"    > 0.5 %</Option>'
		out += '<Option value="100"   > 1 %</Option>'
		out += '<Option value="150"   > 1.5 %</Option>'
		out += '<Option value="200"   > 2 %</Option>'
		out += '<Option value="300"   > 3 %</Option>'
		out += '<Option value="500"   > 5 %</Option>'
		out += '<Option value="1000"  > 10 %</Option>'
		out += '</List></Field>'
	return out


################################################################################
class _DeviceCache(dict):
	"""Lazy-refresh cache of Indigo device objects.

	After a state write (updateStatesOnServer / updateStateOnServer) call
	mark_dirty(devId) instead of immediately re-fetching from the Indigo server.
	The next read of that device key triggers a single IPC round-trip to pick up
	server-computed derived states (e.g. onOffState recalculated from
	brightnessLevel).  Reads of non-dirty entries are zero-cost — one set
	membership check plus a plain dict lookup.

	__contains__ ('in' operator) is intentionally NOT overridden: guard checks
	such as  'if devId in deviceCopiesFromIndigo'  must not trigger a fetch.
	"""

	__slots__ = ("_plugin", "_dirty", "_fetching")

	def __init__(self, plugin):
		"""
		Initialise with a back-reference to the owning Plugin instance.

		Args:
		    plugin (Plugin): the Plugin instance used to call getIndigoDevice.
		"""
		super().__init__()
		self._plugin = plugin
		self._dirty: set = set()
		self._fetching: set = set()   # re-entrancy guard: devIds currently being fetched

	def mark_dirty(self, devId: int) -> None:
		"""
		Schedule devId for a lazy re-fetch on the next read.

		Call this immediately after updateStatesOnServer / updateStateOnServer
		instead of calling getIndigoDevice() right away.

		Args:
		    devId (int): Indigo device ID to mark as needing a refresh.
		"""
		self._dirty.add(devId)

	def __getitem__(self, devId):
		"""
		Return the cached device, delegating to getIndigoDevice() if dirty.

		getIndigoDevice() is the single place that fetches from Indigo, updates
		the cache, and clears the dirty flag.

		Args:
		    devId (int): Indigo device ID to retrieve.

		Returns:
		    indigo.device: the (possibly just-refreshed) cached device object.
		"""
		if devId in self._dirty and devId not in self._fetching:
			self._fetching.add(devId)
			try:
				self._plugin.getIndigoDevice(devId)   # updates cache + clears dirty as side effect
			finally:
				self._fetching.discard(devId)
		return super().__getitem__(devId)

	def get(self, devId, default=None):
		"""
		Return the cached device or default, delegating to getIndigoDevice() if dirty.

		Args:
		    devId (int): Indigo device ID to retrieve.
		    default: value to return when devId is absent from the cache.

		Returns:
		    indigo.device or default.
		"""
		if devId in self._dirty and devId not in self._fetching:
			self._fetching.add(devId)
			try:
				self._plugin.getIndigoDevice(devId)   # updates cache + clears dirty as side effect
			finally:
				self._fetching.discard(devId)
		return super().get(devId, default)


################################################################################
class Plugin(indigo.PluginBase):
	########################################
	# Loading and Starting Methods
	########################################

	# Load Plugin
	########################################
	def __init__(self, pluginId, pluginDisplayName, pluginVersion, pluginPrefs):
		"""
		Initialize plugin instance, loading preferences and setting up all internal data structures and tracking dictionaries for multi-bridge Hue control.

		Args:
		    pluginId (str): the Indigo plugin ID string
		    pluginDisplayName (str): the human-readable plugin display name
		    pluginVersion (str): the plugin version string
		    pluginPrefs (indigo.Dict): the plugin preferences dictionary

		Returns:
		    None
		"""
		super(Plugin, self).__init__(pluginId, pluginDisplayName, pluginVersion, pluginPrefs)
		self.tagAvailable = deviceTags.setup("hue", "FBC02D", self)	# Indigo 2026.1 device tags: True if this Indigo has them (tag name, default color, this plugin)
		indigo.server.log('Starting plugin initialization.')
		self.hostId 					= pluginPrefs.get('hostId', '')	# Username/key used to access Hue bridge Old
		self.hostIds 					= json.loads(pluginPrefs.get("hostIds", '{"0":""}'))	# Username/key used to access Hue bridge for multiple bridge
		for ii in range(kHueBridges):
			if str(ii) not in self.hostIds :
				self.hostIds[str(ii)] = ''
		self.pluginShortName 			= 'Hue Lights'

		# 
		if int(pluginVersion.split(".")[0]) >= 7:
			self.rgbIndigoMax 			= 100.
		else:
			self.rgbIndigoMax 			= 255.

		self.rgbmaxAPi1 				= 255.

		self.rgbmaxAPi2 				= 100.
	
		self.readEventTimerPrefs(pluginPrefs)
		self.NumberOfSecondsEventTimeOut = 660 # = 11 minutes, = 1 minute more than max sec wo..
		self.lastCheckifListenerIsRunning	= 0		
		
		### one list for all devices on all bridges related to indigo devices
		self.controlDeviceList 			= dict()	    # list of virtual dimmer device IDs that control bulb devices
		self.brighteningList 			= list()	    # list of device IDs being brightened
		self.dimmingList 				= list()			# list of device IDs being dimmed
		### one for each bridge read from bridge
		self.paired 					= copy.copy({'0':False,'1':False,'2':False,'3':False,'4':False})	# if paired with Hue bridge or not

		self.ipAddresses 				= {'0':""}	    # Hue bridge IP addresses
		defHubVersions 					= {'0':kPossibleHubVersions[0],'1':kPossibleHubVersions[0],'2':kPossibleHubVersions[0],'3':kPossibleHubVersions[0],'4':kPossibleHubVersions[0]}
		defAPIVersions 					= {'0':kPossibleAPIVersions[0],'1':kPossibleAPIVersions[0],'2':kPossibleAPIVersions[0],'3':kPossibleAPIVersions[0],'4':kPossibleAPIVersions[0]}
		defEnabled 						= {'0':True,'1':True,'2':True,'3':True,'4':True}

		self.hubVersion 				= json.loads(pluginPrefs.get('hubVersion', json.dumps(defHubVersions)))
		if "1" not in self.hubVersion: self.hubVersion = copy.copy(defHubVersions)

		self.apiVersion					= json.loads(pluginPrefs.get('apiVersion', json.dumps(defAPIVersions)))
		if "1" not in self.apiVersion: self.apiVersion = copy.copy(defAPIVersions)

		self.hubIsEnabled				= json.loads(pluginPrefs.get('hubIsEnabled', json.dumps(defEnabled)))
		if "1" not in self.hubIsEnabled: self.hubIsEnabled = copy.copy(defEnabled)

		self.scenesV2					= dict()
		self.httpS 						= {'1':'http','2':'https'}
		self.listenThread 				= dict()
		self.deviceUpdateList 			= dict()
		self._lastEventId				= dict()	# per-hub last SSE event id, persists across listener restarts (for Last-Event-ID resume + gap detection)
		self._reconnectLog				= list()	# rolling history of eventstream reconnects (kept to the last 100), shown in print-stats

		self.addNewMotionAreas 			= True
		self.ignoreBridgeHome			= True

		self.hubNumberSelected 			= '0'    # default hub number
		self._errorThrottle				= dict()    # doErrorLog gate: key -> {'last','suppressed','text','level','throttle'}
		self._errorThrottleLock			= threading.Lock()  # doErrorLog runs from SSE/dimmer/delayed-action threads
		self.selHubNumberLast			= 0
		self.unsupportedDeviceWarned 	= False	# Boolean. Was user warned this device isn't supported?
		self.usersListSelection 		= ''	# String. The Hue whilelist user ID selected in action UIs.
		self.sceneListSelection 		= ''	# String. The Hue scene ID selected in action UIs.
		self.groupListSelection 		= ''	# String. The Hue group ID selected in action UIs.
		self.maxPresetCount 			= int(pluginPrefs.get('maxPresetCount', '30'))	# Integer. The maximum number of Presets to use and store.

		self.lastReminderHubNumberNotPresent = time.time()
		self.lastGWConfirmClick 		= 0
		self.doAutoCreateNow 			= time.time() + 50
		self.doAutoCreateLast			= time.time()
		self.ignoreMovedDevice			= dict()  #for move old to new brigde process
		self.updateList 				= dict()
		self.bridgeRequestsSession		= dict()
		self._latestGroupActionToken	= dict()  # devId -> float token; deduplicates per-lamp SSE events for group actions
		self._motionHealthEvents		= dict()  # motion-area name -> rolling list of health-change timestamps (last hour)
		self._lastV1GroupRead			= dict()  # devId -> wall-clock of last readv1 group fetch; coalesces bursts to one read/sec
		self.bridgesAvailable 			= dict()
		self.bridgesAvailableSelected	= ''
		self.findHueBridgesNowForce		= 0
		self.tryAutoCRepeat 			= 60
		self.tryAutoCreatePairTimeWindow = 0
		self.tryAutoCreatePairValuesDict = dict()
		self.pairedBridgeExec 			= ''
		self.missingOnHubs				= dict()
		# Set initial values for activity flags
		self.HTTPGet					= {"sensors":0,"lights":0,"groups":0,"all":0,"v2":0}
		self.lastTimeHTTPGet			= {str(xx) : copy.copy(self.HTTPGet) for xx in range(kHueBridges) }

		self.lastTimeFor				= {"BrightenDim":0,		"checkMissing":0, 	"error":0,		"stateUpdate":0, 	"autoCreate":0 , "getHueConfig":0, "cleanUpIndigoTables":0, "checkIfBridgeUpdates":0}
		self.deltaRefresh				= {"sensors":1.1, 	"lights":5.1, 	"groups":5.15, 	"all":200.1, "v2":500,  "BrightenDim":0.1,	"checkMissing":600,	"error":300.1,	"stateUpdate":5.03,	"autoCreate":100., "getHueConfig": 20, "cleanUpIndigoTables":20, "checkIfBridgeUpdates":30}
		self.bytesSend					= dict()



		self.hubNumberSelectedOld		= ''
		self.hubNumberSelectedNew		= ''
		self.deviceCopiesFromIndigo		= _DeviceCache(self)

		# these files are saved to the prefs dic
		self.saveFileTime				= ['default',time.time() + 100]
		self.lastWrite					= 0
		self.allV1Data 					= {'0':dict()}   # Entire Hue bridge configuration dictionary.
		self.indigoIdToService			= dict()
		self.serviceidToIndigoId		= {str(xx) : dict() for xx in range(kHueBridges) }
		self._id_v1Index				= {str(xx) : dict() for xx in range(kHueBridges) }  # id_v1 → indigoId reverse lookup
		self.ignoreDevices				= dict()
		self.deviceList 				= dict()			# list of device IDs to monitor (one list for all devices on all bridges)
		self.hueDeviceIdToIndigoId		= dict()
		self.allV2Data					= {str(xx) : {'devices':dict(), 'services':dict()} for xx in range(kHueBridges)}



##############  common for all plugins ############
		self.getInstallFolderPath		= indigo.server.getInstallFolderPath()+'/'
		self.indigoPath					= indigo.server.getInstallFolderPath()+'/'
		self.indigoRootPath 			= indigo.server.getInstallFolderPath().split('Indigo')[0]
		self.pathToPlugin 				= self.completePath(os.getcwd())
		self.showLoginTest 				= pluginPrefs.get('showLoginTest', kDefaultPluginPrefs['showLoginTest'])

		self.pluginVersion				= pluginVersion
		self.pluginId					= pluginId
		self.pluginName					= pluginId.split('.')[-1]
		self.myPID						= os.getpid()
		self.pluginState				= 'init'

		self.MACuserName				= pwd.getpwuid(os.getuid())[0]

		self.MAChome					= os.path.expanduser('~')
		self.userIndigoDir				= self.MAChome + '/indigo/'
		self.indigoPreferencesPluginDir = self.getInstallFolderPath+'Preferences/Plugins/'+self.pluginId+'/'
		self.indigoPluginDirOld			= self.userIndigoDir + self.pluginShortName+'/'
		self.PluginLogFile				= indigo.server.getLogsFolderPath(pluginId=self.pluginId) +'/plugin.log'
		self.bridgeBusy = {'max delay':0.}




		formats=	{   logging.THREADDEBUG: "%(asctime)s %(msg)s",
						logging.DEBUG:       "%(asctime)s %(msg)s",
						logging.INFO:        "%(asctime)s %(msg)s",
						logging.WARNING:     "%(asctime)s %(msg)s",
						logging.ERROR:       "%(asctime)s.%(msecs)03d\t%(levelname)-12s\t%(name)s.%(funcName)-25s %(msg)s",
						logging.CRITICAL:    "%(asctime)s.%(msecs)03d\t%(levelname)-12s\t%(name)s.%(funcName)-25s %(msg)s" }

		date_Format = { logging.THREADDEBUG: "%Y-%m-%d %H:%M:%S",		# 5
						logging.DEBUG:       "%Y-%m-%d %H:%M:%S",		# 10
						logging.INFO:        "%Y-%m-%d %H:%M:%S",		# 20
						logging.WARNING:     "%Y-%m-%d %H:%M:%S",		# 30
						logging.ERROR:       "%Y-%m-%d %H:%M:%S",		# 40
						logging.CRITICAL:    "%Y-%m-%d %H:%M:%S" }		# 50
		formatter = LevelFormatter(fmt="%(msg)s", datefmt="%Y-%m-%d %H:%M:%S", level_fmts=formats, level_date=date_Format)

		self.plugin_file_handler.setFormatter(formatter)
		self.indiLOG = logging.getLogger("Plugin")
		self.indiLOG.setLevel(logging.THREADDEBUG)

		# plugin.log is the DETAILED log: the file handler must accept debug-level records, otherwise the
		# "Log messages in" config option cannot work. Messages logged at level 10 (sendDeviceUpdatesTo=10)
		# go ONLY to plugin.log, and level-20 messages go to BOTH — but only if the file handler's level is
		# low enough to pass them. Indigo leaves this handler above INFO by default, so level-10/20 records
		# were being dropped from plugin.log (they still showed in the Indigo log). Lower it here.
		self.plugin_file_handler.setLevel(logging.THREADDEBUG)
		self.indigo_log_handler.setLevel(logging.INFO)

		self.indiLOG.log(20,"initializing  ... ")
		self.indiLOG.log(20,"path To files:          =================")
		self.indiLOG.log(10,"indigo                  {}".format(self.indigoRootPath))
		self.indiLOG.log(10,"installFolder           {}".format(self.indigoPath))
		self.indiLOG.log(10,"plugin.py               {}".format(self.pathToPlugin))
		self.indiLOG.log(20,"detailed logging        {}".format(self.PluginLogFile))
		if self.showLoginTest:
			self.indiLOG.log(20,"testing logging levels, for info only: ")
			self.indiLOG.log( 0,"logger  enabled for     0 ==> TEST ONLY ")
			self.indiLOG.log( 5,"logger  enabled for     THREADDEBUG    ==> TEST ONLY ")
			self.indiLOG.log(10,"logger  enabled for     DEBUG          ==> TEST ONLY ")
			self.indiLOG.log(20,"logger  enabled for     INFO           ==> TEST ONLY ")
			self.indiLOG.log(30,"logger  enabled for     WARNING        ==> TEST ONLY ")
			self.indiLOG.log(40,"logger  enabled for     ERROR          ==> TEST ONLY ")
			self.indiLOG.log(50,"logger  enabled for     CRITICAL       ==> TEST ONLY ")
		self.indiLOG.log(10,"Plugin short Name       {}".format(self.pluginShortName))
		self.indiLOG.log(10,"my PID                  {}".format(self.myPID))
		self.indiLOG.log(10,"Achitecture             {}".format(platform.platform()))
		self.indiLOG.log(10,"OS                      {}".format(platform.mac_ver()[0]))
		self.indiLOG.log(10,"indigo V                {}".format(indigo.server.version))
		self.indiLOG.log(10,"python V                {}.{}.{}".format(sys.version_info[0], sys.version_info[1] , sys.version_info[2]))

###############  END common for all plugins ############

		return

	# Unload Plugin
	########################################
	def __del__(self):
		"""
		Call the parent class destructor to clean up the plugin instance.

		Returns:
		    None
		"""
		indigo.PluginBase.__del__(self)
		return


	# Startup
	########################################
	def startup(self):
		"""
		Run startup tasks including loading persisted JSON data, initializing presets, and starting the bridge discovery thread.

		Returns:
		    None
		"""

		self.getDebugLevels()
		if self.decideMyLog("Init"): self.indiLOG.log(10,"Startup called.")
		# Perform an initial version check.
		if self.decideMyLog("Init"): self.indiLOG.log(10,"Running plugin version check (if enabled).")

		self.startTimeForbytesReceived  = time.time()

		self.indiLOG.log(10,"checking directory: {}".format(self.indigoPreferencesPluginDir))
		if not os.path.isdir(self.indigoPreferencesPluginDir):
			self.indiLOG.log(10,"making directory: {}".format(self.indigoPreferencesPluginDir))
			os.mkdir(self.indigoPreferencesPluginDir)
		self.readFiles()

		# change history + time-weight accumulators for the min/max/average / change/trend states
		self.averagesCounts = dict()
		self.changedValues = dict()
		self.changedValuesSaveLast = time.time()
		try:
			if os.path.isfile(self.indigoPreferencesPluginDir+"changedValues.json"):
				f = open(self.indigoPreferencesPluginDir+"changedValues.json", "r")
				self.changedValues = json.loads(f.read())
				f.close()
				for devIdS in copy.copy(self.changedValues):
					try:
						if int(devIdS) not in indigo.devices: del self.changedValues[devIdS]
					except: del self.changedValues[devIdS]
		except	Exception as e:
			self.changedValues = dict()
			if "{}".format(e).find("None") == -1: self.indiLOG.log(40,"", exc_info=True)



		# Prior to version 1.2.0, the "presets" property did not exist in the plugin preferences.
		#   If that property does not exist, add it.
		# As of version 1.2.6, there were 30 presets instead of 10.
		# As of 1.6.11, the maximum number of presets is now a global variable that can be changed later.
		if not self.pluginPrefs.get('presets', False):
			if self.decideMyLog("Init"): self.indiLOG.log(10,"pluginPrefs lacks presets.  Adding.")
			# Add the empty presets list to the prefs.
			self.pluginPrefs['presets'] = list()
			# Start a new list of empty presets.
			presets = list()
			for aNumber in range(1,self.maxPresetCount + 1):
				# Create a blank sub-list for storing preset name and preset states.
				preset = list()
				# Add the preset name.
				preset.append("Preset {}".format(aNumber))
				# Add the empty preset states Indigo dictionary
				preset.append(indigo.Dict())
				# Add the sub-list to the empty presets list.
				presets.append(preset)
			# Add the new list of empty presets to the prefs.
			self.pluginPrefs['presets'] = presets
			if self.decideMyLog("Init"): self.indiLOG.log(10,"pluginPrefs now contains {} Presets.".format(self.maxPresetCount) )
		# If presets exist, make sure there are the correct number of them.
		else:
			presets = self.pluginPrefs.get('presets', "")
			presetCount = len(presets)
			if self.decideMyLog("Init"): self.indiLOG.log(10,"pluginPrefs contains {} presets.".format(presetCount))
			# If there are fewer Presets in the prefs than the maxPresetCount, add the reset.
			if presetCount < self.maxPresetCount:
				self.indiLOG.log(20,"Preset Memories number increased to {}.".format(self.maxPresetCount))
				if self.decideMyLog("Init"): self.indiLOG.log(10,"... Adding {} presets to bring total to {}.".format(self.maxPresetCount - presetCount, self.maxPresetCount) )
				for aNumber in range(presetCount + 1,self.maxPresetCount + 1):
					# Add ever how many presets are needed to make a total of the maximum presets allowed.
					# Create a blank sub-list for storing preset name and preset states.
					preset = list()
					# Add the preset name.
					preset.append('Preset {}'.format(aNumber))
					# Add the empty preset states Indigo dictionary
					preset.append(indigo.Dict())
					# Add the sub-list to the empty presets list.
					presets.append(preset)
				# Replace the list of Presets in the prefs with the new list.
				self.pluginPrefs['presets'] = presets
				self.indiLOG.log(20,"... {} Presets added.  There are now {} Presets.".format(self.maxPresetCount - presetCount, self.maxPresetCount) )
			# If there are more presets than are allowed by maxPresetCount, remove the extra Presets.
			elif presetCount > self.maxPresetCount:
				if self.decideMyLog("Init"): self.indiLOG.log(10,"... Deleting the last {} Presets to bring the total to {}.".format(presetCount - self.maxPresetCount, self.maxPresetCount))
				self.indiLOG.log(30,"WARNING:  You've decreased the number of Preset Memories, so we're deleting the last {} Presets to bring the total to {}.  This cannot be undone.".format(presetCount - self.maxPresetCount, self.maxPresetCount) )
				for aNumber in range(presetCount - 1,self.maxPresetCount - 1,-1):
					# Remove every Preset after the maxPresetCount limit, starting from the last Preset and moving backward up the list of Presets.
					# If this Preset has data in it, log it in the Indigo log before deleting it.
					preset = presets[aNumber]
					presetName = preset[0]
					presetData = preset[1]
					if len(presetData) > 0:
						# Preset has data in it.
						try:
							# Prior to version 1.2.4, this key did not exist in the presets.
							presetRate = self.pluginPrefs['presets'][aNumber][2]
							# Round the saved preset ramp rate to the nearest 10th.
							presetRate = round(presetRate, 1)
						except Exception:
							# Key probably doesn't exist. Proceed as if no rate was saved.
							presetRate = -1
							pass

						# Display the Preset data in the Indigo log.
						logRampRate = "{} sec.".format(presetRate)
						if presetRate == -1:
							logRampRate = "(none specified)"
						self.indiLOG.log(20,"... Preset {} ({}) has data. The following data will be deleted:\nRamp Rate: {}\n{}".format(aNumber + 1, presetName, logRampRate, presetData))
					# Now delete the Preset.
					del presets[aNumber]
					self.indiLOG.log(20,"... Preset {} deleted.".format(aNumber + 1))

		if self.decideMyLog("Init"): self.indiLOG.log(10,"pluginPrefs are:\n{}".format(self.pluginPrefs))

		self.applyGeneralPrefs(self.pluginPrefs)

		self.addNewMotionAreas 			= True
		self.ignoreBridgeHome			= True
		self.handleFolder()

		self.trackSpecificDevice = 0
		self.updateAllHueLists(autocreate=False)

		self.findHueBridgesDict = dict()
		self.findHueBridgesDict['thread']  = threading.Thread(name='findHueBridges', target=self.findHueBridges)
		self.findHueBridgesDict['thread'].start()
		self.findHueBridgesDict["status"] = "init"

		# Detect plugin version upgrade; deviceStartComm will recalculate lumen states per device.
		try:
			self.newPluginVersion = False
			lastVersion = self.pluginPrefs.get('lastPluginVersion', '')
			if not lastVersion:
				self.newPluginVersion = True
			elif lastVersion != self.pluginVersion:
				self.newPluginVersion = True
			if self.newPluginVersion:
				if self.decideMyLog("Init"): self.indiLOG.log(10, "Plugin upgraded {} → {}; lumen states will be recalculated in deviceStartComm.".format(lastVersion or "first run", self.pluginVersion))
			self.pluginPrefs['lastPluginVersion'] = self.pluginVersion
		except Exception as ee:
			self.indiLOG.log(30, "startup version check error: {}".format(ee))

		return

	# delete Devices
	########################################
	def deviceDeleted(self, device):
		"""
		Remove the deleted device from deviceCopiesFromIndigo and deviceList tracking dicts.

		Args:
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		if device.id in self.deviceCopiesFromIndigo:
			# Remove from id_v1 index before dropping from cache
			v1 = self.deviceCopiesFromIndigo[device.id].states.get('id_v1', '')
			if v1:
				hub = device.pluginProps.get('hubNumber', '0')
				self._id_v1Index.get(hub, {}).pop(v1, None)
			del self.deviceCopiesFromIndigo[device.id]
		if device.id in self.deviceList:
			del self.deviceList[device.id]


	# Start Devices
	########################################
	def deviceStartComm(self, device):
		"""
		Register the device in deviceList and initialize its states and properties when communication starts.

		Args:
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		statsSqlIgnore.applyLater(device.id)	# statistics states into the SQL logger or not (device edit / plugin config)
		deviceTags.deviceStart(device)	# Indigo 2026.1 device tags: the tag of this plugin, color from the plugin config
		if self.decideMyLog("Init"): self.indiLOG.log(10,"Starting device: {}".format(device.name))
		try:
			device.setErrorStateOnServer(None)

			# Apply this device's icon on every start (per its style + current on/off state), so icons are
			# correct right after a plugin reload instead of only once the next state update happens.
			# _defaultIconFor returns None for types with no on/off icon (button remotes, bridge) -> left as-is.
			try:
				sel = self._defaultIconFor(device)
				if sel is not None:
					device.updateStateImageOnServer(self._iconFor(device, sel))
			except Exception:
				pass

			# Rebuild the device if needed (fixes missing states and properties).
			self.rebuildDevice(device)

			# Update the device lists and the device states and props.

			hueDeviceId = device.states.get('ownerId',None)
			pluginProps = device.pluginProps
			if "hubNumber" in pluginProps:
				hubNumber = pluginProps.get('hubNumber','0')
				if "bridge" in device.states:
					if device.states.get('bridge',"") != hubNumber:
						self.updateDeviceState(device, 'bridge', hubNumber)


			if device.deviceTypeId == "hueAttributeController":
				if device.id not in self.controlDeviceList:
					try:
						if self.decideMyLog("Init"): self.indiLOG.log(10,"Attribute Control device definition:\n{}".format(device))
					except Exception:
						self.indiLOG.log(30,"Attribute Control device definition cannot be displayed", exc_info=True)
					self.controlDeviceList[device.id] = [device.deviceTypeId, '0','0']
			# Hue Groups
			elif device.deviceTypeId in kGroupDeviceTypeIDs:
				if device.id not in self.deviceList:
					indigodevCat = "groupId"
					try:
						if self.decideMyLog("Init"): self.indiLOG.log(10,"Hue Group device definition:\n{}".format(device))
					except Exception:
						self.indiLOG.log(30,"Hue Group device definition cannot be displayed", exc_info=True)
					if indigodevCat in pluginProps:
						self.deviceList[device.id] = {'typeId':device.deviceTypeId, 'hubNumber':hubNumber,  "indigoCat": indigodevCat, "indigoV1Number":pluginProps.get(indigodevCat,'0'), "hueDeviceId":hueDeviceId}
					else:
						self.deviceList[device.id] = {'typeId':device.deviceTypeId, 'hubNumber':'0', "indigoCat": indigodevCat, 'indigoV1Number':'0', "hueDeviceId":hueDeviceId}
					id_v1 = "/groups/" + str(pluginProps.get(indigodevCat,'0'))
					if device.states['id_v1'] != id_v1:
						self.updateDeviceState(device, "id_v1", id_v1)


					if self.decideMyLog("Init"): self.indiLOG.log(10,"Hue device deviceList:\n{}".format(device.id))
			# Other Hue Devices, bulbs, sensors
			else:

				if device.id not in self.deviceList:
					try:
						if self.decideMyLog("Init"): self.indiLOG.log(10,"Hue device definition:\n{}".format(device))
					except Exception:
						# With versions of Indigo sometime prior to 6.0, if any device name had
						#   non-ASCII characters, the above "try" will fail, so we have to show
						#   this error instead of the actual bulb definition.
						self.indiLOG.log(30,"Hue Group device definition cannot be displayed", exc_info=True)
					#self.indiLOG.log(20,"Hue adding devid for light {}, #:{}".format(device.name, device.id ))
					for indigodevCat, huecat in _indigoDevIdtoV1Types:
						if indigodevCat in pluginProps:
							self.deviceList[device.id] = {'typeId':device.deviceTypeId, 'hubNumber':hubNumber, "indigoCat": indigodevCat, "indigoV1Number":pluginProps.get(indigodevCat,'0'), "hueDeviceId":hueDeviceId}
							id_v1 = "/"+huecat + "/" + str(pluginProps.get(indigodevCat,'0'))
							if device.states['id_v1'] != id_v1:
								self.updateDeviceState(device, "id_v1", id_v1)
					for v2devs, huecat in [['hueContactSensor', 'contact']]:
						if v2devs == device.deviceTypeId:
							self.deviceList[device.id] = {'typeId':device.deviceTypeId, 'hubNumber':hubNumber, "indigoCat": None, "indigoV1Number":None, "hueDeviceId":hueDeviceId}


			# fix onOffState.ui:  remove manual setting for std on off strings. they dont need to be set. 
			if device.states.get("onOffState.ui","--") in ["on", "off"]:
				self.updateDeviceState(device, [{"key":"onOffState", "value": device.onState, "uiValue":"" }])

			if hueDeviceId is not None:
				self.hueDeviceIdToIndigoId[hueDeviceId] = device.id
			#self.deviceCopiesFromIndigo[device.id] = self.getIndigoDevice(device.id, calledFrom="deviceStartComm")
		except Exception:
			self.indiLOG.log(30,"", exc_info=True)

		# On plugin upgrade recalculate lumen so ON devices don't show lumen=0 from the new default.
		if getattr(self, 'newPluginVersion', False) and 'lumen' in device.states:
			try:
				lumenMax = int(device.pluginProps.get('lumenMax', 600))
				if not device.states.get('onOffState', False):
					lumen = 0
				else:
					lumen = int(int(device.states.get('brightnessLevel', 0)) * lumenMax / 100 + 0.5)
				if device.states.get('lumen', -1) != lumen:
					self.updateDeviceState(device, 'lumen', lumen, uiValue=str(lumen), calledFrom="deviceStartComm")
					if self.decideMyLog("Init"): self.indiLOG.log(10, "lumen recalc on upgrade: {} → {}".format(device.name, lumen))
			except Exception as ee:
				self.indiLOG.log(30, "lumen recalc error for {}: {}".format(device.name, ee))

		return


	# Stop Devices
	########################################
	def deviceStopComm(self, device):
		"""
		Remove the device from deviceList and controlDeviceList when communication stops.

		Args:
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		if self.decideMyLog("Init"): self.indiLOG.log(10,"Stopping device: {}".format(device.name) )
		if device.deviceTypeId == "hueAttributeController":
			if device.id in self.controlDeviceList:
				del self.controlDeviceList[device.id]
		else:
			if device.id in self.deviceList:
				del self.deviceList[device.id]
			## must also be removed from control dev list KW
			if device.id in self.controlDeviceList:
				del self.controlDeviceList[device.id]


	# Shutdown
	########################################
	def shutdown(self):
		"""
		Log a shutdown message when the plugin is shutting down.

		Returns:
		    None
		"""
		if self.decideMyLog("Init"): self.indiLOG.log(10,"Plugin shutdown called.")


	# read + range-clamp the two eventstream restart thresholds from a prefs dict or a config valuesDict
	########################################
	def readEventTimerPrefs(self, prefs):
		"""
		Read and range-clamp the eventstream restart thresholds into self.

		Args:
		    prefs (dict/indigo.Dict): pluginPrefs at startup, or valuesDict from the config dialog

		Returns:
		    None
		"""
		try:	restart = int(prefs.get('NumberOfSecondsEventRestart', kDefaultPluginPrefs["NumberOfSecondsEventRestart"]))		# main (keepalive) restart threshold
		except Exception:	restart =  kDefaultPluginPrefs["NumberOfSecondsEventRestart"]
		self.NumberOfSecondsEventRestart  = min(minMaxEventRecovery["NumberOfSecondsEventRestart"][1], max(minMaxEventRecovery["NumberOfSecondsEventRestart"][0], restart))

		try:	woMsg = int(prefs.get('NumberOfSecondsEventWoMessage', kDefaultPluginPrefs["NumberOfSecondsEventWoMessage"]))		# fallback (watchdog) threshold
		except Exception:	woMsg =  kDefaultPluginPrefs["NumberOfSecondsEventWoMessage"]
		self.NumberOfSecondsEventWoMessage  = min(minMaxEventRecovery["NumberOfSecondsEventWoMessage"][1], max(minMaxEventRecovery["NumberOfSecondsEventWoMessage"][0], woMsg))


	# read + apply the general prefs shared across startup / validatePrefsConfigUi / closedPrefsConfigUi
	########################################
	def applyGeneralPrefs(self, prefs):
		"""
		Read and apply the general plugin prefs shared by startup and the config-dialog callbacks.

		Args:
		    prefs (dict/indigo.Dict): pluginPrefs at startup, or valuesDict from the config dialog

		Returns:
		    None
		"""
		# timeScaleFactor is stored as an int-like string (menu). Legacy float values (with '.') are migrated x10.
		temp = str(prefs.get('timeScaleFactor', kDefaultPluginPrefs['timeScaleFactor']))
		if temp.find(".") > -1:
			temp = str(int(float(temp) * 10.))
			self.pluginPrefs['timeScaleFactor'] = temp
		try:	self.timeScaleFactor = float(temp) / 10.
		except Exception:	self.timeScaleFactor = 1.

		self.timeScaleFactorAPIV2 = float(kDefaultPluginPrefs['timeScaleFactorAPIV2'])	# config for this is disabled; the value is fixed

		try:	self.sendDeviceUpdatesTo = int(prefs.get('sendDeviceUpdatesTo', kDefaultPluginPrefs['sendDeviceUpdatesTo']))
		except Exception:	self.sendDeviceUpdatesTo = 20

		self.searchForStringinFindHueBridge = prefs.get('searchForStringinFindHueBridge', kDefaultPluginPrefs['searchForStringinFindHueBridge'])

		# ON-command brightness policy: 'default' (use each light's Default Brightness) or 'last' (restore last brightness)
		self.onBrightnessMode = prefs.get('onBrightnessMode', kDefaultPluginPrefs['onBrightnessMode'])
		# Plugin-wide Default Brightness (%) used by lights whose Default Brightness source is 'plugin'
		try:	self.defaultBrightnessGlobal = int(prefs.get('defaultBrightnessGlobal', kDefaultPluginPrefs['defaultBrightnessGlobal']))
		except Exception:	self.defaultBrightnessGlobal = 80

		# plugin-wide device-icon style; each device may override it (iconStyle prop) or follow this ('standard')
		self.iconStyle = prefs.get('iconStyle', kDefaultPluginPrefs['iconStyle'])

	########################################
	# Standard Plugin Methods
	########################################
	# Run a Concurrent Thread for Status Updates
	########################################
	def runConcurrentThread(self):
		"""
		Main plugin loop that polls the Hue bridge for updates and dispatches state changes to Indigo devices.

		Returns:
		    None
		"""
		if self.decideMyLog("Init"): self.indiLOG.log(10,"Starting runConcurrentThread.")


		self.getALLIndigoDevices()
		
		self.testOnOff()

		self.pluginState = "loop"
		# Set the maximum loop counter value based on the highest of the above activity threshold variables.
		self.printHueData({"whatToPrint":"NoHudevice", "sortBy":""},"")
		self.printHueData({"whatToPrint":"NoIndigoDevice", "sortBy":""},"OnlySupportedDevices")
		
			
		self.startdelayedActionThreads()
		self.handleFolder()
		self.indiLOG.log(20,"... initialized")
		#self.indiLOG.log(20,f" apiVersion: {self.apiVersion}")
		# Auto-detect each paired bridge's API version at startup (self-heal). An unreachable bridge keeps
		# its stored version, so a momentarily-offline Pro bridge is never downgraded to v1.
		for xx in list(self.ipAddresses):
			if self.isvalidIP(self.ipAddresses.get(xx, "")):
				self.detectAndSetBridgeApi(xx, "startup")
		sleepTimeDefault = 2.
		sleepTime = sleepTimeDefault
		for xx in self.ipAddresses:
			if self.isvalidIP(self.ipAddresses[xx]) and self.apiVersion[xx] == "1":
				sleepTime = 0.5
				break
		lastSleep =  0
		#self.indiLOG.log(20,"sleeptime in loop :{:.1f}".format(sleepTime))
		self.forceNewDevices(dict(),"")
		self.startDimmerThread()
		self.startTimeForbytesReceived  = time.time()
		
		try:
			while True:
				self.checkIfListenerIsRunning()

				## Give Indigo Some Time ##
				if time.time() - lastSleep < sleepTime: continue
				lastSleep = time.time()

				self.sleep(sleepTime)

				self.updateAllHueLists(autocreate=False) # check if we need to get all data

				self.checkMissing()

				self.testIfUpdateTypes() # individual v1 get data

				self.flushErrorThrottle()

				self.excecStatesUpdate()

				self.testIfRestartPairing()

				self.checkIfcleanUpIndigoTables()

				if time.time() - self.doAutoCreateNow > 10: self.checkIfnewDevices()

				if time.time() - self.saveFileTime[1] > 0:
					self.saveFiles()

				self.moveAveragesToLastDay()
				self.saveChangedValues()

				dt = int(time.time() - self.startTimeForbytesReceived)
				if self.decideMyLog("PrintStats"):
					if dt%(3600*24) == 1: # every 24 hours
						self.printHueData({'whatToPrint':'bytesSend', 'sortBy':""},"")

			# End While True loop.

		except self.StopThread:
			if self.decideMyLog("Init"): self.indiLOG.log(10,"runConcurrentThread stopped.")
			pass


		self.saveFiles(force=True)
		self.saveChangedValues(force=True)
		self.pluginState = "stop"
		self.findHueBridgesDict['status'] = "stop"
		self.delayedActionThread['status'] = "stop"
		self.dimmerThread['status'] = "stop"

		time.sleep(0.2)
		if self.decideMyLog("Init"): self.indiLOG.log(10,"runConcurrentThread exiting.")
		return

	# testOnOff
	########################################
	def testOnOff(self):
		"""
		Test on/off and brightness state update behavior on a hardcoded specific Indigo device.

		Returns:
		    None
		"""
		return 
		devName = "Hue_light_1_92_Go table lamp 1 office"

		devstates = {"start":{"onOffState":"","brightnessLevel":""}}
		dev = indigo.devices[devName]
		self.updateDeviceState(dev, 'onOffState', True, uiValue="")
		dev = indigo.devices[devName]
		devstates["start"]["onOffState"] = dev.states["onOffState"]
		devstates["start"]["brightnessLevel"] = dev.states["brightnessLevel"]


		self.updateDeviceState(dev, 'brightnessLevel', 0)
		devstates["0"] = {}
		dev = indigo.devices[devName]
		devstates["0"]["onOffState"] = dev.states["onOffState"]
		devstates["0"]["brightnessLevel"] = dev.states["brightnessLevel"]

		dev = indigo.devices[devName]
		
		devstates =dev.states
		
		indigo.server.log(f"\n\n{devstates}\n\n")

	# readFiles
	########################################
	def readFiles(self):
		"""
		Load persisted JSON data files from the plugin preferences directory into internal data structures.

		Returns:
		    None
		"""
	
		#alwas create new list of scenes available, might be deleted.
		if False and os.path.isfile(self.indigoPreferencesPluginDir+"scenesV2.json"):
			try:
				with open(self.indigoPreferencesPluginDir+"scenesV2.json","r") as f:
					self.scenesV2 = json.loads(f.read())
			except Exception as e:
				self.indiLOG.log(30,"readFiles scenesV2.json error: {}".format(e))

		if os.path.isfile(self.indigoPreferencesPluginDir+"allV1Data.json"):
			try:
				with open(self.indigoPreferencesPluginDir+"allV1Data.json","r") as f:
					self.allV1Data = json.loads(f.read())
			except Exception as e:
				self.indiLOG.log(30,"readFiles allV1Data.json error: {}".format(e))

		if os.path.isfile(self.indigoPreferencesPluginDir+"indigoIdToService.json"):
			try:
				with open(self.indigoPreferencesPluginDir+"indigoIdToService.json","r") as f:
					self.indigoIdToService = json.loads(f.read())
			except Exception as e:
				self.indiLOG.log(30,"readFiles indigoIdToService.json error: {}".format(e))

		if os.path.isfile(self.indigoPreferencesPluginDir+"serviceidToIndigoId.json"):
			try:
				with open(self.indigoPreferencesPluginDir+"serviceidToIndigoId.json","r") as f:
					self.serviceidToIndigoId = json.loads(f.read())
			except Exception as e:
				self.indiLOG.log(30,"readFiles serviceidToIndigoId.json error: {}".format(e))

		if False and os.path.isfile(self.indigoPreferencesPluginDir+"allV2Data.json"):
			try:
				with open(self.indigoPreferencesPluginDir+"allV2Data.json","r") as f:
					self.allV2Data = json.loads(f.read())
			except Exception as e:
				self.indiLOG.log(30,"readFiles allV2Data.json error: {}".format(e))

		if False and os.path.isfile(self.indigoPreferencesPluginDir+"deviceList.json"):
			try:
				with open(self.indigoPreferencesPluginDir+"deviceList.json","r") as f:
					self.deviceList = json.loads(f.read())
			except Exception as e:
				self.indiLOG.log(30,"readFiles deviceList.json error: {}".format(e))

		if os.path.isfile(self.indigoPreferencesPluginDir+"ignoreDevices.json"):
			try:
				with open(self.indigoPreferencesPluginDir+"ignoreDevices.json","r") as f:
					self.ignoreDevices = json.loads(f.read())
			except Exception as e:
				self.indiLOG.log(30,"readFiles ignoreDevices.json error: {}".format(e))
		return

	# saveFiles
	########################################
	def saveFiles(self, force=False):
		"""
		Save internal data dicts (allV1Data, allV2Data, deviceList, scenesV2, etc.) to JSON files in the plugin preferences directory.

		Args:
		    force (bool, default False): if True, bypass timing throttles and force the operation

		Returns:
		    None
		"""

		if not force:
			if not self.decideMyLog("WriteData"):  
				self.saveFileTime[1] = time.time() + 1200
				return

			if time.time() - self.saveFileTime[1] < 0:
				return

			if time.time() - self.lastWrite < 130:
				return

		self.indiLOG.log(10,"reason: {}; Writing hue config files to {}".format(self.saveFileTime[0], self.indigoPreferencesPluginDir))
		self.saveFileTime[1] = time.time() + 1200
		self.lastWrite = time.time()

		with open(self.indigoPreferencesPluginDir+"scenesV2.json","w") as f:
			f.write(json.dumps(self.scenesV2, indent=2))

		with open(self.indigoPreferencesPluginDir+"allV2Data.json","w") as f:
			f.write(json.dumps(self.allV2Data, indent=2))

		with open(self.indigoPreferencesPluginDir+"deviceList.json","w") as f:
			f.write(json.dumps(self.deviceList, indent=2))

		with open(self.indigoPreferencesPluginDir+"allV1Data.json","w") as f:
			f.write(json.dumps(self.allV1Data, indent=2))

		with open(self.indigoPreferencesPluginDir+"serviceidToIndigoId.json","w") as f:
			f.write(json.dumps(self.serviceidToIndigoId, indent=2))

		with open(self.indigoPreferencesPluginDir+"ignoreDevices.json","w") as f:
			f.write(json.dumps(self.ignoreDevices, indent=2))

		return

	# brighteningAndDimmingDevices
	########################################
	def brighteningAndDimmingDevices(self):
		"""
		Thread loop that increments or decrements brightness for devices in the brightening/dimming lists every 0.2 seconds.

		Returns:
		    None
		"""
		while self.dimmerThread['status'] == "run":
			try:
				self.sleep(0.2)
				if time.time() - self.lastTimeFor['BrightenDim'] < self.deltaRefresh['BrightenDim']: continue
				self.lastTimeFor['BrightenDim']= time.time()
				for brightenDeviceId in self.brighteningList:
					# Make sure the device is in the deviceList.
					if brightenDeviceId in self.deviceList:
						# Increase the brightness level by 10 percent.
						brightenDevice = self.deviceCopiesFromIndigo[brightenDeviceId]
						hubNumber = brightenDevice.states.get('bridge')
						brightness = brightenDevice.states['brightnessLevel']
						if self.decideMyLog("Loop"): self.indiLOG.log(10,"Brightness: {}".format(brightness))
						brightness += 12
						if self.decideMyLog("Loop"): self.indiLOG.log(10,"Updated to: {}".format(brightness))
						if brightness >= 100:
							brightness = 100
							# Log the event to Indigo log.
							self.indiLOG.log(20,"Sent Hue Lights  \"{}\" stop brightening".format(brightenDevice.name))
							self.brighteningList.remove(brightenDeviceId)
							# Get the bulb status (but only if paired with the bridge).
							if self.paired.get(hubNumber, False):
								self.getBulbStatus(brightenDeviceId)
								# Log the new brightness.
								self.indiLOG.log(20,"Sent Hue Lights  \"{}\" status request (received: 100)".format(brightenDevice.name))
							else:
								if self.decideMyLog("Loop"): self.indiLOG.log(10,"Not currently paired with Hue bridge. Status update skipped.")
						# Convert percent-based brightness to 255-based brightness.
						brightness = int(round(brightness * 255.0 / 100.0))
						# Set brightness to new value, with 0.5 sec ramp rate and no logging.
						self.doBrightness(brightenDevice, brightness, 0.5, False)
					# End if brightenDeviceId is in self.deviceList.
				# End loop through self.brighteningList.

				# Go through the devices waiting to be dimmed.
				for dimDeviceId in self.dimmingList:
					# Make sure the device is in the deviceList.
					if dimDeviceId in self.deviceList:
						# Decrease the brightness level by 10 percent.
						dimDevice = self.deviceCopiesFromIndigo[dimDeviceId]
						hubNumber = dimDevice.states.get('bridge')
						brightness = dimDevice.states['brightnessLevel']
						brightness -= 12
						if brightness <= 0:
							brightness = 0
							# Log the event to Indigo log.
							self.indiLOG.log(20,"Sent Hue Lights  \"{}\" stop dimming".format(dimDevice.name ))
							self.dimmingList.remove(dimDeviceId)
							# Get the bulb status (but only if we're paired with the bridge).
							if self.paired.get(hubNumber, False):
								self.getBulbStatus(dimDeviceId)
								# Log the new brightness.
								self.indiLOG.log(20,"Sent Hue Lights \"{}\" status request (received: 0)".format(dimDevice.name ))
							else:
								if self.decideMyLog("Loop"): self.indiLOG.log(10,"Not currently paired with Hue bridge. Status update skipped.")

						# Convert percent-based brightness to 255-based brightness.
						brightness = int(round(brightness * 255.0 / 100.0))
						# Set brightness to new value, with 0.5 sec ramp rate and no logging.
						self.doBrightness(dimDevice, brightness, 0.5, False)
					# End if dimDeviceId is in self.deviceList.
				# End loop through self.dimmingList.
			except self.StopThread:
				return	# plugin is shutting down
			except Exception:
				# log and keep the thread alive — a single bad device must not kill hold-to-dim permanently
				self.indiLOG.log(40,"", exc_info=True)
		return


	# start search for new sensors
	########################################
	def startSearchNewSwitches(self, valuesDict, y):
		"""
		Send HTTP POST to the Hue bridge to start a sensor discovery scan.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    y (any): unused second callback argument

		Returns:
		    None
		"""

		try:
			hubNumber = valuesDict.get('hubNumber', "")
			if hubNumber == "":
				return

			command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/sensors".format(self.ipAddresses[hubNumber], self.hostIds[hubNumber])
			self.indiLOG.log(20,"Sending search request to {} (via HTTP POST).".format(command))
			self.setBridgeBusy(hubNumber, command,calledFrom="startSearchNewSwitches")
			r = self._getBridgeSession(hubNumber).post(command, data="", timeout=kTimeout)
			responseData = json.loads(r.content)
			self.resetBridgeBusy(hubNumber, command, len(r.content))
			try:
				if "success" in responseData[0]:
					self.indiLOG.log(20,"search started {}".format(responseData))
				else:
					self.indiLOG.log(30,"search not started {}".format(responseData))
			except:
					self.indiLOG.log(30,"search not started {}".format(responseData))
		except Exception:
			self.indiLOG.log(30,"", exc_info=True)
		self.resetBridgeBusy(hubNumber, "", 0)

		return

	# start search for new lights
	########################################
	def startSearchNewLights(self, valuesDict,y):
		"""
		Send HTTP POST to the Hue bridge to start a light discovery scan.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    y (any): unused second callback argument

		Returns:
		    None
		"""

		try:
			hubNumber = valuesDict.get('hubNumber', "")
			if hubNumber == "":
				return

			command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/lights".format(self.ipAddresses[hubNumber], self.hostIds[hubNumber])
			self.indiLOG.log(20,"Sending search request to {} (via HTTP POST).".format(command))
			self.setBridgeBusy(hubNumber, command,calledFrom="startSearchNewLights")
			r = self._getBridgeSession(hubNumber).post(command, data="", timeout=kTimeout)
			responseData = json.loads(r.content)
			self.resetBridgeBusy(hubNumber, command, len(r.content))
			try:
				if "success" in responseData[0]:
					self.indiLOG.log(20,"search started {}".format(responseData))
				else:
					self.indiLOG.log(30,"search not started {}".format(responseData))
			except:
					self.indiLOG.log(30,"search not started {}".format(responseData))
		except Exception:
			self.indiLOG.log(30,"", exc_info=True)
		self.resetBridgeBusy(hubNumber, "", 0)
		return

	# handleFolder
	########################################
	def handleFolder(self, valuesDict=None, mode=None):
		"""
		Resolve or create the Indigo device folder for new Hue devices.

		Args:
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    mode (str, default None): operation mode string (e.g. 'background')

		Returns:
		    indigo.Dict: updated valuesDict with hueFolderName resolved
		"""

		if valuesDict is None:
			valuesDict = dict()

		if len(valuesDict.get('hueFolderName','') ) < 2:
			valuesDict['hueFolderName'] = self.pluginPrefs.get("folderNameForNewDevices", kDefaultPluginPrefs["folderNameForNewDevices"])
		try:
			self.hueFolderID = indigo.devices.folders[valuesDict['hueFolderName']].id
		except Exception:
			self.hueFolderID = 0

		if self.hueFolderID == 0:
			try:
				ff = indigo.devices.folder.create(valuesDict['hueFolderName'])
				self.hueFolderID = ff.id
				self.indiLOG.log(20,"folder:\"{}\" created, id = {} ".format(valuesDict['hueFolderName']  , self.hueFolderID))
			except:
				self.indiLOG.log(30,"folder:\"{}\" creation did not work, will use root folder ".format(valuesDict['hueFolderName']))
				self.hueFolderID = 0

		return 	valuesDict


	#
	########################################
	def forceNewDevices(self, valuesDict, mode):
		"""
		Reset all HTTP timing variables to force an immediate refresh of all Hue bridge data.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    mode (str): operation mode string (e.g. 'background')

		Returns:
		    indigo.Dict: valuesDict passed through unchanged
		"""
		self.lastTimeHTTPGet = {str(xx) : copy.copy(self.HTTPGet) for xx in range(kHueBridges) }
		self.lastTimeFor['getHueConfig'] = 0
		self.doAutoCreateLast  = 0
		self.doAutoCreateNow = 0
		return valuesDict

	#
	########################################
	def autocreateNewDevicesV1(self, valuesDict, mode):
		"""
		Auto-create Indigo devices for V1 API Hue lights, sensors, and groups not yet in Indigo.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    mode (str): operation mode string (e.g. 'background')

		Returns:
		    None
		"""

		valuesDict =  self.handleFolder(valuesDict, mode=mode)
		if time.time() - self.doAutoCreateLast < 30: return

		self.doAutoCreateNow = time.time() + self.deltaRefresh['autoCreate']
		self.doAutoCreateLast = time.time()

		self.createdLights = 0
		self.createdSensors = 0
		self.createdGroups = 0


		if valuesDict.get('createLights',False):
			for hubNumber in self.allV1Data:
				if not self.hubIsEnabled[hubNumber]: continue
				if self.apiVersion[hubNumber] == "2": continue
				if "lights" not in self.allV1Data[hubNumber]: continue
				theDict = self.allV1Data[hubNumber]['lights']
				for theID in theDict:
					deviceTypeId = ""
					if hubNumber+"/light/"+theID in self.ignoreDevices: continue

					if hubNumber in self.ignoreMovedDevice and 'lights' in self.ignoreMovedDevice[hubNumber] and theID in self.ignoreMovedDevice[hubNumber]['lights']: continue

					hueDevice = theDict[theID]

					for typId in kmapHueTypeToIndigoDevType:
						ll = len(typId)
						if hueDevice['type'][0:ll].find(typId) == 0:
							deviceTypeId = kmapHueTypeToIndigoDevType[typId][0]
							break

					if deviceTypeId  == "":
						if  mode != "background":
							self.indiLOG.log(10,"autocreateNewDevicesV1 light  Bridge:{:>2s}; id:{:>3s}, type:{:25s}      not supported".format(hubNumber, theID, hueDevice['type']))
						continue

					found = False
					for devId in self.deviceCopiesFromIndigo:
						dev = self.deviceCopiesFromIndigo[devId]
						#f dev.deviceTypeId != deviceTypeId: continue
						if str(theID) == str(dev.pluginProps.get('bulbId', "xx")) and  hubNumber == str(dev.pluginProps.get('hubNumber', "xx")):
							found = True
							if  mode != "background":
								self.indiLOG.log(10,"autocreateNewDevicesV1 light  Bridge:{:>2s}; id:{:>3s}, type:{:25s}      already exists".format(hubNumber, theID, hueDevice['type']))
							break

					if not found:
						theName = hueDevice['name']
						name = "Hue_{}_{}_{}_{}".format(self.pluginPrefs.get('lightPrefix',kDefaultPluginPrefs['lightPrefix']), hubNumber, theID, theName)
						if name in indigo.devices:
							self.indiLOG.log(10,"autocreateNewDevicesV1 light  {} from Bridge:{:>2s} already exists, can not be re-created".format(name, hubNumber ))
							continue
						address = ""
						props = dict()
						props['hubNumber'] = hubNumber
						props['bulbId'] = theID
						props['type'] = hueDevice['type']
						props['modelId'] = hueDevice['modelid']
						props['defaultBrightness'] = "80"
						props['defaultBrightnessSource'] = "plugin"
						props['gamut'] = "C"
						props['rate'] = "0.5"
						props['noOnRampRate'] = False
						props['noOffRampRate'] = False
						props['logChanges'] = self.pluginPrefs.get('logDefaultForNewDevices', "off") == "on"
						props = self.validateDeviceConfigAutoCreate(props, deviceTypeId, 0)[1]
						try:
							dev = indigo.device.create(		# light
								protocol		= indigo.kProtocol.Plugin,
								address			= address,
								name			= name,
								description		= "created by bridge scan",
								pluginId		= self.pluginId,
								deviceTypeId	= deviceTypeId,
								folder			= self.hueFolderID,
								props			= props
								)
							self.deviceCopiesFromIndigo[dev.id] = self.getIndigoDevice(dev.id, calledFrom="autocreateNewDevicesV1, createLights")
							props = dev.pluginProps
							newProps = self.validateDeviceConfigAutoCreate(props, deviceTypeId, dev.id)
							self.updateDeviceState(dev, [
								{'key': 'uniqueId',    'value': hueDevice.get('uniqueid', '-')},
								{'key': 'type',        'value': hueDevice.get('type', "")},
								{'key': 'bridge',      'value': hubNumber},
								{'key': 'modelId',     'value': hueDevice['modelid']},
								{'key': 'id_v1',       'value': '/lights/' + theID},
								{'key': 'nameOnBridge','value': hueDevice['name']},
							])
							dev.replacePluginPropsOnServer(newProps[1])
							self.indiLOG.log(30,"autocreateNewDevicesV1 light  Bridge:{:>2s}; hue-id:{:>3s}, hue-type:{:25s}, mapped to indigo-deviceTypeId:{:27s} create {:40s} (details in plugin.log)".format( hubNumber, theID, hueDevice['type'], deviceTypeId, name))
							self.indiLOG.log(10,"props:{}".format( props))
							self.deviceCopiesFromIndigo[dev.id] = self.getIndigoDevice(dev.id, calledFrom="autocreateNewDevicesV1, createLights")
							self.createdLights +=1
						except Exception:
							self.indiLOG.log(40,"", exc_info=True)
							self.indiLOG.log(40,"name:{}, deviceTypeId:{}, dict:{}".format(name, deviceTypeId, hueDevice) )
							try:
								oldDev = indigo.devices[name]	# cache is keyed by devId, not name
								self.indiLOG.log(40,"existing deviceTypeId:{}, props:{}".format(oldDev.deviceTypeId, str(oldDev.pluginProps)))
							except Exception: pass


		if valuesDict.get('createSensors',False):
			for hubNumber in self.allV1Data:
				if not self.hubIsEnabled[hubNumber]: continue
				if self.apiVersion[hubNumber] == "2": continue
				if "sensors" not in self.allV1Data[hubNumber]: continue
				theDict = self.allV1Data[hubNumber]['sensors']
				for theID in theDict:
					if hubNumber+"/sensor/"+theID in self.ignoreDevices: continue
					if hubNumber in self.ignoreMovedDevice and 'sensors' in self.ignoreMovedDevice[hubNumber] and theID in self.ignoreMovedDevice[hubNumber]['sensors']: 
						devExists = True
						continue
					hueDevice = theDict[theID]

					theType = hueDevice['type'] # eg ZLLRelativeRotary, ZLLSwitch, ..
					modelid = hueDevice['modelid']
					productname = hueDevice.get('productname',"").lower().removeprefix("hue").strip().split()	# strip("hue") would eat characters, not the word

					devExists = None
					for devId in self.deviceCopiesFromIndigo:
						dev = self.deviceCopiesFromIndigo[devId]
						props = dev.pluginProps
						if dev.states.get('bridge',"") != hubNumber: continue
						if 'sensorId' not in props: continue
						if dev.pluginProps.get('sensorId',"") == theID:
							devExists = dev
							break

					if devExists:
						continue

					# test if type is supported  .. ZLLPresence, -> hueMotionSensor
					if theType not in kmapSensorTypeToIndigoDevType:
						continue

					# now check if there are different devtyps
					deviceTypeId = ""
					if len(kmapSensorTypeToIndigoDevType[theType]) > 1: # eg ZLLSwitch -> ['hueDimmerSwitch', 'hueSmartButton', 'hueWallSwitchModule','hueRotaryWallSwitches'],
						for indigoType in kmapSensorTypeToIndigoDevType[theType]:
							if indigoType in kmapSensordevTypeToModelId: # eg hueDimmerSwitch -> ['RWL020', 'RWL021', 'RWL022']
								for modelType in kmapSensordevTypeToModelId[indigoType]: # RWL020 == modelid ?
									if modelType == modelid:
										deviceTypeId = indigoType
										break
							if deviceTypeId != "": break

						if deviceTypeId == "":
							for indigoType in kmapSensorTypeToIndigoDevType[theType]:
								for namePart in productname:
									if indigoType.lower().find(namePart) > -1:
										deviceTypeId = indigoType
										self.indiLOG.log(30,"autocreateNewDevicesV1  new  sensor   from Bridge:{:>2s}  id:{}, devTypeid:{},  no match for modelid:{}, using closests devtype: {}  ".format(hubNumber , theID, theType , modelid, deviceTypeId))
										break
								if deviceTypeId != "": break
					else:
						deviceTypeId = kmapSensorTypeToIndigoDevType[theType][0]


					if deviceTypeId == "":
						continue

					if 	deviceTypeId in kSwitchTypeIDs:	prefix = "switchPrefix"
					else:								prefix = "sensorPrefix"
					name = "Hue_{}_{}_{}_{}".format(self.pluginPrefs.get(prefix,kDefaultPluginPrefs[prefix]), hubNumber, theID, hueDevice['name'])
		
					exists = False
					for devId in self.deviceCopiesFromIndigo:
						dev = self.deviceCopiesFromIndigo[devId]
						if name == dev.name:
							self.indiLOG.log(20,"autocreateNewDevicesV1 sensor  {} from Bridge:{:>2s} deviceTypeId:{}, modelid:{}, type:{}, devTypeid:{},  already exists, can not be re-created".format(name, hubNumber , deviceTypeId, modelid, theType, dev.deviceTypeId ))
							exists = True
							break
					if exists: continue

					address = ""
					props = dict()
					props['hubNumber'] = hubNumber
					props['sensorId'] = theID
					props['modelId'] = modelid
					props['type'] = hueDevice['type']
					props['logChanges'] = self.pluginPrefs.get('logDefaultForNewDevices', "off") == "on"

					try:
						dev = indigo.device.create(		# sensor
							protocol		= indigo.kProtocol.Plugin,
							address			= address,
							name			= name,
							description		= "created by bridge scan",
							pluginId		= self.pluginId,
							deviceTypeId	= deviceTypeId,
							folder			= self.hueFolderID,
							props			= props
							)
						self.deviceCopiesFromIndigo[dev.id] = self.getIndigoDevice(dev.id, calledFrom="autocreateNewDevicesV1, createLights")
						props = dev.pluginProps
						self.updateDeviceState(dev, [
							{'key': 'uniqueId',    'value': hueDevice.get('uniqueid', '-')},
							{'key': 'type',        'value': hueDevice.get('type', "")},
							{'key': 'bridge',      'value': hubNumber},
							{'key': 'modelId',     'value': modelid},
							{'key': 'id_v1',       'value': '/sensors/' + theID},
							{'key': 'nameOnBridge','value': hueDevice['name']},
						])
						newProps = self.validateDeviceConfigAutoCreate(props, deviceTypeId, dev.id)
						dev.replacePluginPropsOnServer(newProps[1])
						self.indiLOG.log(30,"autocreateNewDevicesV1 sensor Bridge:{:>2s}; hue-id:{:>3s}, hue-type:{:25s}/{}, mapped to indigo-deviceTypeId:{:27} create {:40s} (details in plugin.log)".format( hubNumber, theID, theType, modelid, deviceTypeId, name))
						self.indiLOG.log(10,"props:{}".format( props))
						self.deviceCopiesFromIndigo[dev.id] = self.getIndigoDevice(dev.id, calledFrom="autocreateNewDevicesV1, createSensors")
						self.createdSensors +=1
					except Exception:
						self.indiLOG.log(40,"", exc_info=True)
						self.indiLOG.log(40,"name:{}, deviceTypeId:{}, dict:{}".format(name, deviceTypeId, hueDevice))
						try:
							oldDev = indigo.devices[name]	# cache is keyed by devId, not name
							self.indiLOG.log(40,"existing deviceTypeId:{}, props:{}".format(oldDev.deviceTypeId, str(oldDev.pluginProps)))
						except Exception: pass

		if valuesDict.get('createGroups',False):
			deviceTypeId = "hueGroup"
			for hubNumber in self.allV1Data:
				if not self.hubIsEnabled[hubNumber]: continue
				if self.apiVersion[hubNumber] == "2": continue
				if "groups" not in self.allV1Data[hubNumber]: continue
				theDict = self.allV1Data[hubNumber]['groups']
				for theID in theDict:
					if hubNumber+"/group/"+theID in self.ignoreDevices: continue
					if hubNumber in self.ignoreMovedDevice and 'groups' in self.ignoreMovedDevice[hubNumber] and theID in self.ignoreMovedDevice[hubNumber]['groups']: continue
					found = False
					hueDevice = theDict[theID]
					for devId in self.deviceCopiesFromIndigo:
						dev = self.deviceCopiesFromIndigo[devId]
						if dev.deviceTypeId != deviceTypeId: continue
						if str(theID) == str(dev.pluginProps.get('groupId', "xx")) and  hubNumber == str(dev.states.get('bridge', "xx")):
							found = True
							if False and mode != "background":
								self.indiLOG.log(10,"autocreateNewDevicesV1 group  Bridge:{:>2s}; id:{:>3s}; type:{:25s}      already exists".format(hubNumber, theID, hueDevice['type']))
							break

					if not found:
						name = "Hue_group_{}_{}_{}".format(hubNumber, theID, hueDevice['name'])
						if name in indigo.devices:
							continue
							#self.indiLOG.log(10,"autocreateNewDevicesV1 group  {} from Bridge:{:>2s} already exists, can not be re-created".format(name, hubNumber ))

						address = ""
						props = dict()
						props['hubNumber'] = hubNumber
						props['groupId'] = theID
						props['type'] = hueDevice['type']
						props['rate'] = "1"
						props['gamut'] = "C"
						props['noOnRampRate'] = False
						props['noOffRampRate'] = False
						props['groupClass'] = ""
						props['logChanges'] = self.pluginPrefs.get('logDefaultForNewDevices', "off") == "on"
						try:
							dev = indigo.device.create(		# group
								protocol		= indigo.kProtocol.Plugin,
								address			= address,
								name			= name,
								description		= "created by bridge scan",
								pluginId		= self.pluginId,
								deviceTypeId	= deviceTypeId,
								folder			= self.hueFolderID,
								props			= props
								)
							self.deviceCopiesFromIndigo[dev.id] = self.getIndigoDevice(dev.id, calledFrom="autocreateNewDevicesV1, createLights")
							props = dev.pluginProps
							self.updateDeviceState(dev, [
								{'key': 'type', 'value': hueDevice.get('type',"")},
								{'key': 'id_v1', 'value': '/groups/'+theID},
								{'key': 'bridge', 'value': hubNumber},
								{'key': 'nameOnBridge', 'value': hueDevice['name']},
							])
							newProps = self.validateDeviceConfigAutoCreate(props, deviceTypeId, dev.id)
							dev.replacePluginPropsOnServer(newProps[1])
							self.indiLOG.log(30,"autocreateNewDevicesV1 group  Bridge:{:>2s}; hue-id:{:>3s}, hue-type:{:25s}, mapped to indigo-deviceTypeId:{:27} create {:40s} (details in plugin.log)".format( hubNumber, theID, hueDevice['type'], deviceTypeId, name))
							self.indiLOG.log(10,"props:{}".format(props))
							self.deviceCopiesFromIndigo[dev.id] = self.getIndigoDevice(dev.id, calledFrom="autocreateNewDevicesV1, createGroups")
							self.createdGroups +=1
						except Exception:
							self.indiLOG.log(40,"", exc_info=True)
							self.indiLOG.log(40,"name:{}, deviceTypeId:{}, dict:{}".format(name, deviceTypeId, hueDevice))
							try:
								oldDev = indigo.devices[name]	# cache is keyed by devId, not name
								self.indiLOG.log(40,"existing deviceTypeId:{}, props:{}".format(oldDev.deviceTypeId, str(oldDev.pluginProps)))
							except Exception: pass


		if (mode == "background" and (self.createdLights > 0 or self.createdSensors > 0 or self.createdGroups > 0)   ) or mode != "background":
			self.indiLOG.log(30,"autocreateNewDevicesV1 Lights  --  #of NEW Indigo devices created:{} ".format(self.createdLights))
			self.indiLOG.log(30,"autocreateNewDevicesV1 Sensors --  #of NEW Indigo devices created:{} ".format(self.createdSensors))
			self.indiLOG.log(30,"autocreateNewDevicesV1 Groups  --  #of NEW Indigo devices created:{} ".format(self.createdGroups))
		return

	# autocreateV2Devices
	########################################
	def autocreateV2Devices(self, calledFrom=""):
		"""
		Trigger creation of Indigo devices for all V2 API Hue devices across all enabled bridges.

		Args:
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""
		self.createdLights = 0
		self.createdSensors = 0
		self.createdGroups = 0

		self.makeV2DevicesAll(calledFrom=calledFrom)
		return

	# general get http command
	########################################
	def commandToHub_HTTP(self, hubNumber, cmd, errorsDict=None, errDict1="", errDict2=""):
		"""
		Send HTTP GET to the Hue bridge and return the parsed JSON response.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    cmd (str): the API endpoint path to GET from the bridge
		    errorsDict (indigo.Dict, default None): error dictionary accumulating validation errors
		    errDict1 (str, default ""): key name for the primary error field in errorsDict
		    errDict2 (str, default ""): key name for the secondary/alert error field in errorsDict

		Returns:
		    tuple: (bool success, dict responseData, indigo.Dict errorsDict)
		"""
		# Make sure the device selected is a Hue device.
		#   Get the device info directly from the bridge.

		try:
			if errorsDict is None:
				errorsDict = dict()
			jsonData = dict()
			ipAddress = self.ipAddresses[hubNumber]
			if not self.isvalidIP(ipAddress):
				if ipAddress == "":
					return (False, "", errorsDict) # this happens during setup of hub, for some time ip number is not defined, suppress error msg
				errorText = self.doErrorLog("hub#:{} no valid IP number: >>{}<<".format(hubNumber, ipAddress))
				errorsDict[errDict1] = errorText
				errorsDict[errDict2] += errorsDict[errDict1]
				return (False, "", errorsDict)

			command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/{}" .format(ipAddress, self.hostIds[hubNumber], cmd)
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Sending URL request: {}".format(command) )
			try:
				self.setBridgeBusy(hubNumber, command,calledFrom="commandToHub_HTTP")
				r = self._getBridgeSession(hubNumber).get(command, timeout=kTimeout)
				self.resetBridgeBusy(hubNumber, command, len(r.content))
				#if cmd == "" or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(20,"Sending URL request: {}, bytes returned: {}   ...{}".format(command, len(r.content), str(r.content)[0:100]) )

			except requests.exceptions.Timeout:
				errorText = self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on. (1)".format(ipAddress, kTimeout))
				errorsDict[errDict1] = errorText
				errorsDict[errDict2] += errorsDict[errDict1]
				self.resetBridgeBusy(hubNumber, "", 0)
				return (False, "", errorsDict)
			except requests.exceptions.ConnectionError:
				self._createBridgeSession(hubNumber, force=True)   # drop stale connection
				self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
				if self.decideMyLog("Special"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Data cmd:{}".format(command) )
				errorText = self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(2)".format(ipAddress))
				# (removed) backdating the SSE listener's lastMessage to force the old no-message watchdog:
				# that watchdog is gone (a quiet stream is not a failure), and the SSE socket detects a real
				# outage on its own via keepalive. Backdating here would only skew the event-frequency stats.
				errorsDict[errDict1] = errorText
				errorsDict[errDict2] += errorsDict[errDict1]
				self.resetBridgeBusy(hubNumber, "", 0)
				return (False, "", errorsDict)
			except Exception :
				self.indiLOG.log(40,"", exc_info=True)
				self.resetBridgeBusy(hubNumber, "", 0)
				return (False, "", errorsDict)

			if self.decideMyLog("ReadFromBridge"): self.indiLOG.log(10,"Data from bridge: {}".format(r.content.decode("utf-8")) )
			# Convert the response to a Python object.
			try:
				self.resetBridgeBusy(hubNumber, "", 0)
				if len(r.content) > 2:
					jsonData = json.loads(r.content)
				else:
					errorsDict[errDict1] = "Error retrieving Hue device data from bridge. See Indigo log."
					errorsDict[errDict2] += errorsDict[errDict1]
					return (False, "",  errorsDict)
					
			except Exception:
				# There was an error in the returned data.
				self.indiLOG.log(40,"", exc_info=True)
				errorsDict[errDict1] = "Error retrieving Hue device data from bridge. See Indigo log."
				errorsDict[errDict2] += errorsDict[errDict1]
				return (False, "",  errorsDict)
			self.resetBridgeBusy(hubNumber, "", 0)
			return True, jsonData, errorsDict
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		self.resetBridgeBusy(hubNumber, "", 0)
		return False, jsonData, errorsDict


	# start or reconnect session to bridge
	########################################
	def _createBridgeSession(self, hubNumber, force=False):
		"""
		Create (or recreate) a persistent requests.Session for hubNumber with retry adapter.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    force (bool, default False): if True, replace any existing session

		Returns:
		    None
		"""
		try:
			if hubNumber not in self.bridgeRequestsSession or force:
				self.bridgeRequestsSession[hubNumber] = {"lastConnect": 0, "session": None}

			session = requests.Session()
			retry = requests.adapters.Retry(
				total=3,
				connect=2,
				read=1,
				backoff_factor=0.3,
				allowed_methods={"GET", "PUT", "POST", "DELETE"},
			)
			adapter = requests.adapters.HTTPAdapter(max_retries=retry)
			session.mount("https://", adapter)
			session.mount("http://",  adapter)
			session.verify = False
			self.bridgeRequestsSession[hubNumber]["session"]     = session
			self.bridgeRequestsSession[hubNumber]["lastConnect"] = time.time()
		except Exception:
			self.indiLOG.log(40, "", exc_info=True)
		return

	def _getBridgeSession(self, hubNumber):
		"""Return the live requests.Session for hubNumber, creating it if needed."""
		entry = self.bridgeRequestsSession.get(hubNumber)
		if entry is None or entry.get("session") is None:
			self._createBridgeSession(hubNumber)
		return self.bridgeRequestsSession[hubNumber]["session"]

	# ---- bridge type / API-version auto-detection ---------------------------
	########################################
	def _detectBridgeApi(self, ipAddress, hostId=""):
		"""Detect a bridge's API version from the apiversion it reports in its config. THREE outcomes:
		  "2"  = Pro:  apiversion major >= 2  (the Hue Bridge Pro reports 2.x).
		  "1"  = old:  apiversion major == 1  (round BSB001 and square BSB002 report 1.x — a square bridge
		               is https/clip-v2 CAPABLE but still reports apiversion 1.x, so we must key on the
		               version, not on https-capability, or a square bridge is wrongly promoted to v2).
		  None = inconclusive: the bridge did not answer at all (down / unreachable). The caller then keeps
		         the last known version and must NOT downgrade a Pro bridge just because it was offline.
		The config endpoint (/api/<key>/config, or /api/0/config unauthenticated) reports apiversion over
		both http (old) and https (pro), so we try both schemes."""
		if not self.isvalidIP(ipAddress): return None
		# 0) reachability gate: no ping reply -> down -> inconclusive (never misread an offline bridge)
		try:
			if self.testBridgeUp(ipAddress) != 0:
				if self.decideMyLog("Init"): self.indiLOG.log(10, "detectBridgeApi {}: ping failed -> inconclusive (keep stored version)".format(ipAddress))
				return None
		except Exception:
			pass
		# 1) read the bridge's UNAUTHENTICATED public config over whichever scheme answers (old=http, pro=https).
		#    /api/config (no key) returns just name/modelid/swversion/apiversion/mac/bridgeid - tiny, and it
		#    avoids pulling the full whitelist that /api/<key>/config returns.
		path = "/api/config"
		cfg = None; usedScheme = None
		for scheme in ("https", "http"):
			try:
				r = requests.get(scheme + "://{}".format(ipAddress) + path, timeout=kTimeout, verify=False, headers={'Connection':'close'})
				j = json.loads(r.content)
				if isinstance(j, dict) and "apiversion" in j:
					cfg = j; usedScheme = scheme
					break
			except Exception:
				continue
		if cfg is None:
			if self.decideMyLog("Init"): self.indiLOG.log(10, "detectBridgeApi {}: no config from https/http -> inconclusive (keep stored version)".format(ipAddress))
			return None	# no config from either scheme -> inconclusive
		model = str(cfg.get("modelid", "")).upper().strip()
		if not model:
			if self.decideMyLog("Init"): self.indiLOG.log(10, "detectBridgeApi {}: config has no modelid -> inconclusive (keep stored version)".format(ipAddress))
			return None
		# modelid IS the discriminator (apiversion is 1.x on every bridge, incl. the Pro, and every recent
		# bridge speaks https/clip-v2, so neither distinguishes old from Pro):
		#   BSB001 (round) / BSB002 (square) -> old -> api v1
		#   BSB003 (Hue Bridge Pro) and anything newer        -> api v2
		ver = "1" if model in ("BSB001", "BSB002") else "2"
		if self.decideMyLog("Init"): self.indiLOG.log(10, "detectBridgeApi {}: modelid={} -> api v{} ({})".format(ipAddress, model, ver, "old" if ver == "1" else "pro"))
		return ver

	def detectAndSetBridgeApi(self, hubNumber, calledFrom=""):
		"""Probe hubNumber and store the detected API version in self.apiVersion / self.hubVersion
		(they move together: old=1/http, pro=2/https). Only changes the stored value on a CONCLUSIVE
		result — if the bridge is unreachable, the last known version is kept (no false downgrade).
		Persists to pluginPrefs and logs any change. Returns the detected version, or None if unreachable."""
		try:
			ipAddress = self.ipAddresses.get(hubNumber, "")
			hostId    = self.hostIds.get(hubNumber, "")
			if not self.isvalidIP(ipAddress): return None
			ver = self._detectBridgeApi(ipAddress, hostId)
			if ver is None:
				if self.decideMyLog("Init"):
					self.indiLOG.log(10, "bridge {}: API-version probe inconclusive (bridge unreachable); keeping api v{}  [{}]".format(
						hubNumber, self.apiVersion.get(hubNumber, "?"), calledFrom))
				return None
			old = self.apiVersion.get(hubNumber, "")
			self.apiVersion[hubNumber] = ver
			self.hubVersion[hubNumber] = ver
			self.pluginPrefs['apiVersion'] = json.dumps(self.apiVersion)
			self.pluginPrefs['hubVersion'] = json.dumps(self.hubVersion)
			kind = "pro (api v2)" if ver == "2" else "old (api v1)"
			if old != ver:
				self.indiLOG.log(20, "bridge {}: detected {}  (was api v{})  [{}]".format(hubNumber, kind, old or "?", calledFrom))
			elif self.decideMyLog("Init"):
				self.indiLOG.log(10, "bridge {}: {} confirmed  [{}]".format(hubNumber, kind, calledFrom))
			return ver
		except Exception:
			self.indiLOG.log(30, "", exc_info=True)
			return None


	# Validate Device Configuration
	# Validate  rgb .. props
	########################################
	def validateRGBWhiteOnOffetc(self, props, deviceTypeId ="", devId="" , devName=""):
		"""
		Validate and update device plugin properties for color/dimmer capabilities based on device type.

		Args:
		    props (dict): device plugin properties dictionary
		    deviceTypeId (str, default ""): the Indigo device type identifier
		    devId (str, default ""): the Indigo device ID
		    devName (str, default ""): the Indigo device name

		Returns:
		    dict: updated plugin properties dictionary with capability flags set
		"""
		newProps = copy.copy(props)
		try:

			if "hubNumber" 	not in props:							newProps['hubNumber'] 							= "0"
			if "logChanges" not in newProps: 						newProps['logChanges'] 							= self.pluginPrefs.get('logDefaultForNewDevices', "off") == "on"
			if deviceTypeId in ksupportsSensorValue:				newProps['SupportsSensorValue']					= ksupportsSensorValue[deviceTypeId]
			if deviceTypeId in ksupportsBatteryLevel:				newProps['SupportsBatteryLevel']				= ksupportsBatteryLevel[deviceTypeId]
			if deviceTypeId in ksupportsOnState:					newProps['SupportsOnState']						= ksupportsOnState[deviceTypeId]
			if deviceTypeId in kSupportsColor:						newProps['SupportsColor']						= kSupportsColor[deviceTypeId]
			if deviceTypeId in kSupportsRGB: 		 				newProps['SupportsRGB']							= kSupportsRGB[deviceTypeId]
			if deviceTypeId in kSupportsWhite:	 					newProps['SupportsWhite']						= kSupportsWhite[deviceTypeId]
			if deviceTypeId in kSupportsWhiteTemperature:			newProps['SupportsWhiteTemperature'] 			= kSupportsWhiteTemperature[deviceTypeId]
			if deviceTypeId in kWhiteTemperatureMin:				newProps['WhiteTemperatureMin']					= kWhiteTemperatureMin[deviceTypeId]
			if deviceTypeId in kWhiteTemperatureMax:				newProps['WhiteTemperatureMax']					= kWhiteTemperatureMax[deviceTypeId]
			if deviceTypeId in kSupportsRGBandWhiteSimultaneously: 	newProps['SupportsRGBandWhiteSimultaneously']	= kSupportsRGBandWhiteSimultaneously[deviceTypeId]
			if deviceTypeId in kIsDimmerDevice: 					newProps['isDimmerDevice']						= kIsDimmerDevice[deviceTypeId]
			if deviceTypeId in kSupportsStatusRequest:				newProps['SupportsStatusRequest']				= kSupportsStatusRequest[deviceTypeId]
			if deviceTypeId in kAllowOnStateChange:					newProps['AllowOnStateChange']					= kAllowOnStateChange[deviceTypeId]

			if deviceTypeId in kTemperatureSensorTypeIDs :
				if not newProps.get('sensorOffset', False):			newProps['sensorOffset'] 						= ""
				if not newProps.get('temperatureScale', False):		newProps['temperatureScale'] 					= "c"

			hubNumber = newProps['hubNumber']
			if hubNumber not in self.ipAddresses:
				for ID in ['bulbId','groupId','sensorId','bulbDeviceId']:
					if ID in newProps:
						self.indiLOG.log(30,"dev Bridge:{}, HueId:{}, type:{}  not correctly setup ---  ipaddress has not been setup for bridge #Hub{}".format(hubNumber, newProps[ID], ID[:-2],  hubNumber) )
						return newProps


			if   'bulbId'		in newProps:						newProps['address'] 							= "{} (Lid:{}-{})".format(self.ipAddresses[hubNumber], hubNumber, newProps['bulbId'])
			elif 'groupId'		in newProps:						newProps['address'] 							= "{} (Gid:{}-{})".format(self.ipAddresses[hubNumber], hubNumber, newProps['groupId'])
			elif 'sensorId'		in newProps:						newProps['address'] 							= "{} (Sid:{}-{})".format(self.ipAddresses[hubNumber], hubNumber, newProps['sensorId'])
			elif 'bulbDeviceId'	in newProps:						newProps['address'] 							= "{} (Aid:{}-{})".format(devId, 					   hubNumber, newProps['bulbDeviceId'])
			else:													newProps['address'] 							= ""

			#self.indiLOG.log(20,"validateRGBWhiteOnOffetc: {}, devtype {} props:{}".format(devName, deviceTypeId, newProps ))

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return newProps


	# Validate  ... brightness settings
	########################################
	def checkBrightness(self, valuesDict, isError, errorsDict):
		"""
		Validate that the defaultBrightness value in valuesDict is an integer between 1 and 100.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    isError (bool): current error flag passed through the validation chain
		    errorsDict (indigo.Dict): error dictionary accumulating validation errors

		Returns:
		    tuple: (bool isError, indigo.Dict errorsDict)
		"""
		# Validate the default BRIGHTNESS is reasonable.
		try:
			if "defaultBrightness" in valuesDict and valuesDict.get('defaultBrightness', "") != "":
				try:
					defaultBrightness = int(valuesDict['defaultBrightness'])
					if defaultBrightness < 1 or defaultBrightness > 100:
						isError = True
						errorsDict['defaultBrightness'] = "The Default Brightness must be a number between 1 and 100."
						errorsDict['showAlertText'] += errorsDict['defaultBrightness'] + "\n\n"
				except ValueError:
					isError = True
					errorsDict['defaultBrightness'] = "The Default Brightness must be a number between 1 and 100."
					errorsDict['showAlertText'] += errorsDict['defaultBrightness'] + "\n\n"
				except Exception as e:
					isError = True
					errorsDict['defaultBrightness'] = "The Default Brightness must be a number between 1 and 100. Error: {}  @line#:{}".format(e,sys.exc_info()[2].tb_lineno)
					errorsDict['showAlertText'] += errorsDict['defaultBrightness'] + "\n\n"
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return isError, errorsDict


	# Validate  ... rate settings
	########################################
	def checkRate(self, valuesDict, isError, errorsDict):
		"""
		Validate that the ramp rate value in valuesDict is a number between 0 and 540 seconds.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    isError (bool): current error flag passed through the validation chain
		    errorsDict (indigo.Dict): error dictionary accumulating validation errors

		Returns:
		    tuple: (bool isError, indigo.Dict errorsDict)
		"""
		# Validate the default RATE is reasonable.
		try:
			if "rate" in valuesDict and valuesDict.get('rate', "") != "":
				try:
					try: rampRate = float(valuesDict['rate'])
					except: rampRate = 0.5
					if rampRate < 0 or rampRate > 540:
						isError = True
						errorsDict['rate'] = "The Ramp Rate must be a number between 0 and 540 in increments of 0.1 seconds."
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
				except ValueError:
					isError = True
					errorsDict['rate'] = "The Ramp Rate must be a number between 0 and 540 in increments of 0.1 seconds."
					errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
				except Exception as e:
					isError = True
					errorsDict['rate'] = "The Ramp Rate must be a number between 0 and 540 in increments of 0.1 seconds. Error: {}  @line#:{}".format(e,sys.exc_info()[2].tb_lineno)
					errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return isError, errorsDict

	# checkTypeOk
	########################################
	def checkTypeOk(self, theDict, typeId, checkType, errorsDict):
		"""
		Check that the selected Hue device type matches the expected type, returning an error if not.

		Args:
		    theDict (dict): data dictionary to check or print
		    typeId (str): the device or action type identifier string
		    checkType (str): expected Hue device type prefix string
		    errorsDict (indigo.Dict): error dictionary accumulating validation errors

		Returns:
		    tuple: (bool isError, indigo.Dict errorsDict)
		"""
		try:
			if theDict.get('type', "")[0:len(checkType)] != checkType:
				errorsDict[typeId] = "The selected device is not a {} device. Please select a {} device to control.".format(typeId, checkType)
				errorsDict['showAlertText'] += errorsDict[typeId]
				return (True,  errorsDict)
			return False, errorsDict
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return (True,  errorsDict)

	# setDefaultSensorProps
	########################################
	def setDefaultSensorProps(self, valuesDict, sensor):
		"""
		Copy sensor metadata (manufacturer, model, type, etc.) from Hue bridge data into valuesDict.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    sensor (dict): the Hue sensor data dictionary from the bridge

		Returns:
		    indigo.Dict: updated valuesDict with sensor metadata fields
		"""
		try:
			valuesDict['enabledOnHub'] 		= True
			valuesDict['manufacturerName'] 	= sensor.get('manufacturername', "")
			valuesDict['modelId'] 			= sensor.get('modelid', "")
			valuesDict['productId'] 		= sensor.get('productname', "")
			valuesDict['nameOnHub'] 		= sensor.get('name', "")
			valuesDict['swVersion'] 		= sensor.get('swversion', "")
			valuesDict['type'] 				= sensor.get('type', "")
			valuesDict['uniqueId'] 			= sensor.get('uniqueid', "")
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return valuesDict

	# validateDeviceConfigUi
	########################################
	def validateDeviceConfigUi(self, valuesDict, typeId, deviceId):
		"""
		Validate device configuration UI, delegating to validateDeviceConfigAutoCreate for attribute controllers.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str): the device or action type identifier string
		    deviceId (int): the Indigo device ID

		Returns:
		    tuple: (bool success, indigo.Dict valuesDict) or (False, valuesDict, errorsDict) on error
		"""
		if typeId == "hueAttributeController":
			return self.validateDeviceConfigAutoCreate(valuesDict, typeId, deviceId)
		return True, valuesDict

	# validateDeviceConfigAutoCreate
	########################################
	def validateDeviceConfigAutoCreate(self, valuesDict, typeId, deviceId):
		"""
		Validate device configuration dialog for attribute controller devices, checking all required fields.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str): the device or action type identifier string
		    deviceId (int): the Indigo device ID

		Returns:
		    tuple: (bool success, indigo.Dict valuesDict) or (False, valuesDict, errorsDict) on error
		"""
		if self.decideMyLog("Starting"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting validateDeviceConfigUi.\n  valuesDict: {}\n  typeId: {}\n  deviceId: {}".format(valuesDict, typeId, deviceId))
		errorsDict = indigo.Dict()
		errorsDict['showAlertText'] = ""
		isError = False

		hubNumber = valuesDict['hubNumber']
		# Bail out before dereferencing anything if the bridge is not configured
		# (self.paired always holds keys '0'-'4', so check ipAddresses instead).
		if hubNumber not in self.ipAddresses or hubNumber not in self.paired:
			errorsDict['hubNumber'] = "This bridge is not configured. Select a configured Hue bridge."
			errorsDict['showAlertText'] += errorsDict['hubNumber']
			return (False, valuesDict, errorsDict)
		ipAddress = self.ipAddresses[hubNumber]
		hostId = self.hostIds[hubNumber]
		deviceAction =  valuesDict.get("deviceAction","EditExisting")


		if not self.paired[hubNumber]:
			isError = True
			errorsDict['bulbId'] = "Not currently paired with the Hue bridge. Close this window and use the Configure... option in the Plugins -> Hue Lights menu to pair with the Hue bridge first."
			errorsDict['showAlertText'] += errorsDict['bulbId']
			return (False, valuesDict, errorsDict)

		valuesDict = self.validateRGBWhiteOnOffetc(valuesDict, deviceTypeId=typeId, devId=deviceId, devName="")
		# Check data based on which device config UI was returned.
		#  -- Lights and On/Off Devices --
		if typeId in kLightDeviceTypeIDs:
			# Make sure a bulb was selected.
			if valuesDict.get('bulbId', "") == "":
				errorsDict['bulbId'] = "Please select a Hue device to control."
				errorsDict['showAlertText'] += errorsDict['bulbId']
				return (False, valuesDict, errorsDict)

			bulbId = valuesDict['bulbId']

			# Make sure the device selected is a Hue device.
			#   Get the device info directly from the bridge.

			retCode, bulb, errorsDict =  self.commandToHub_HTTP( hubNumber, "lights/{}".format(bulbId), errorsDict, errDict1="bulbId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)

			# Populate the appropriate values in the valuesDict.
			valuesDict['manufacturerName'] = bulb.get('manufacturername', "")
			valuesDict['modelId'] = bulb.get('modelid', "")
			valuesDict['nameOnHub'] = bulb.get('name', "")
			valuesDict['swVersion'] = bulb.get('swversion', "")
			valuesDict['type'] = bulb.get('type', "")
			valuesDict['uniqueId'] = bulb.get('uniqueid', "")

			# Make sure the bulb ID isn't used by another device.
			if deviceAction in ['Replace_with_new_Hue_device','EditExisting']:
				for otherDeviceId in copy.copy(self.deviceList):
					if otherDeviceId != deviceId:
						if otherDeviceId not in indigo.devices:
							del self.deviceList[otherDeviceId]
							continue
						otherDevice = self.deviceCopiesFromIndigo[otherDeviceId]
						if valuesDict['bulbId'] == otherDevice.pluginProps.get('bulbId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
							errorsDict['bulbId'] = "This Hue device is already being controlled by the \"{}\" Indigo device. Choose a different Hue bulb to control.".format(otherDevice.name)
							errorsDict['showAlertText'] += errorsDict['bulbId'] + "\n\n"
							return (False, valuesDict, errorsDict)

		#  -- Hue Bulb --
		if typeId == "hueBulb":
			# Make sure this is a Hue color/ambiance light.
			retErr, errorsDict = self.checkTypeOk(bulb, typeId, kHueBulbDeviceIDType, errorsDict)
			if retErr: return (False, valuesDict, errorsDict)

			isError, errorsDict = self.checkBrightness(valuesDict, isError, errorsDict)
			isError, errorsDict = self.checkRate(valuesDict, isError, errorsDict)

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)
			else:
				return (True, valuesDict)

		#  -- Ambiance Lights --
		if typeId == "hueAmbiance":
			# Make sure an ambiance light was selected.
			retErr, errorsDict = self.checkTypeOk(bulb, typeId, kAmbianceDeviceIDType, errorsDict)
			if retErr: return (False, valuesDict, errorsDict)
			isError, errorsDict = self.checkBrightness(valuesDict, isError, errorsDict)
			isError, errorsDict = self.checkRate(valuesDict, isError, errorsDict)

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			else:
				return (True, valuesDict)

		#  -- LightStrips Device --
		elif typeId == "hueLightStrips":
			# Make sure it's a Light Strip device.
			retErr, errorsDict = self.checkTypeOk(bulb, typeId, kLightStripsDeviceIDType, errorsDict)
			if retErr: return (False, valuesDict, errorsDict)
			isError, errorsDict = self.checkBrightness(valuesDict, isError, errorsDict)
			isError, errorsDict = self.checkRate(valuesDict, isError, errorsDict)

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			else:
				return (True, valuesDict)

		#  -- LivingColors Bloom Device --
		elif typeId == "hueLivingColorsBloom":
			# Make sure a Living Colors device was selected.
			retErr, errorsDict = self.checkTypeOk(bulb, typeId, kLivingColorsDeviceIDType, errorsDict)
			if retErr: return (False, valuesDict, errorsDict)
			isError, errorsDict = self.checkBrightness(valuesDict, isError, errorsDict)
			isError, errorsDict = self.checkRate(valuesDict, isError, errorsDict)

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			else:
				return (True, valuesDict)

		#  -- LivingWhites Device --
		elif typeId == "hueLivingWhites":
			# Make sure a Living Whites device was selected.
			retErr, errorsDict = self.checkTypeOk(bulb, typeId, kLivingWhitesDeviceIDType, errorsDict)
			if retErr: return (False, valuesDict, errorsDict)
			isError, errorsDict = self.checkBrightness(valuesDict, isError, errorsDict)
			isError, errorsDict = self.checkRate(valuesDict, isError, errorsDict)

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			else:
				return (True, valuesDict)

		#  -- On/Off Device --
		elif typeId == "hueOnOffDevice":
			retErr, errorsDict = self.checkTypeOk(bulb, typeId, kOnOffOnlyDeviceIDType, errorsDict)
			if retErr: return (False, valuesDict, errorsDict)

			return (True, valuesDict)

		#  -- Hue Group --
		elif typeId == "hueGroup":
			# Make sure a group was selected.
			if valuesDict.get('groupId', "") == "":
				isError = True
				errorsDict['groupId'] = "Please select a Hue Group to control."
				errorsDict['showAlertText'] += errorsDict['groupId']
				return (False, valuesDict, errorsDict)

			groupId = valuesDict['groupId']

			# Make sure the device selected is a Hue group.
			#   Get the group info directly from the bridge.
			retCode, group, errorsDict =  self.commandToHub_HTTP( hubNumber, "groups/{}".format(groupId), errorsDict, errDict1="groupId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)

			# Populate the appropriate values in the valuesDict.
			valuesDict['groupClass'] = group.get('class', "")
			valuesDict['nameOnHub'] = group.get('name', "")
			valuesDict['type'] = group.get('type', "")
			# Make sure the group ID isn't used by another device.
			for otherDeviceId in copy.copy(self.deviceList):
				if otherDeviceId != deviceId:
					if otherDeviceId not in indigo.devices:
						del self.deviceList[otherDeviceId]
						continue
					otherDevice = self.deviceCopiesFromIndigo[otherDeviceId]
					if valuesDict['groupId'] == otherDevice.pluginProps.get('groupId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
						isError = True
						errorsDict['groupId'] = "This Hue group is already being controlled by the \"{}\" Indigo device. Choose a different Hue group to control.".format(otherDevice.name)
						errorsDict['showAlertText'] += errorsDict['groupId'] + "\n\n"

			isError, errorsDict = self.checkBrightness(valuesDict, isError, errorsDict)
			isError, errorsDict = self.checkRate(valuesDict, isError, errorsDict)

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			else:
				return (True, valuesDict)

		# -- Hue Device Attribute Controller (Virtual Dimmer Device) --
		elif typeId == "hueAttributeController":
			# Make sure a Hue device was selected.
			if valuesDict.get('bulbDeviceId', "") == "":
				isError = True
				errorsDict['bulbDeviceId'] = "Please select a Hue device whose attribute will be controlled."
				errorsDict['showAlertText'] += errorsDict['bulbDeviceId']
			elif valuesDict.get('type', "") == kLivingWhitesDeviceIDType:
				isError = True
				errorsDict['bulbDeviceId'] = "LivingWhites type devices have no attributes that can be controlled. Please select a Hue device that supports color or color temperature."
				errorsDict['showAlertText'] += errorsDict['bulbDeviceId']
			elif valuesDict.get('type', "")[0:len(kOnOffOnlyDeviceIDType)] == kOnOffOnlyDeviceIDType:
				isError = True
				errorsDict['bulbDeviceId'] = "On/Off Only type devices have no attributes that can be controlled. Please select a Hue device that supports color or color temperature."
				errorsDict['showAlertText'] += errorsDict['bulbDeviceId']
			# Make sure an Attribute to Control is selected.
			if valuesDict.get('attributeToControl', "") == "":
				isError = True
				errorsDict['attributeToControl'] = "Please select an Attribute to Control."
				errorsDict['showAlertText'] += errorsDict['attributeToControl']

			isError, errorsDict = self.checkRate(valuesDict, isError, errorsDict)

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			else:
				return (True, valuesDict)

		#  -- Hue Motion Sensor (Motion) --
		elif typeId == "hueMotionSensor":
			# Make sure a motion sensor was selected.
			if valuesDict.get('sensorId', "") == "":
				isError = True
				errorsDict['sensorId'] = "Please select a Hue Motion Sensor."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)
			sensorId = valuesDict['sensorId']

			# Make sure the device selected is a Hue sensor device.
			#   Get the device info directly from the bridge.
			retCode, sensor, errorsDict =  self.commandToHub_HTTP( hubNumber, "sensors/{}".format(sensorId), errorsDict, errDict1="sensorId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)


			if sensor.get('modelid', "")[0:len(kMotionSensorDeviceIDs)] != kMotionSensorDeviceIDs:
				isError = True
				errorsDict['sensorId'] = "The selected device is not a Hue Motion Sensor. Please select a Hue Motion Sensor device."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			# Make sure the sensor ID isn't used by another device.
			for otherDeviceId in copy.copy(self.deviceList):
				if otherDeviceId != deviceId:
					if otherDeviceId not in indigo.devices:
						del self.deviceList[otherDeviceId]
						continue
					otherDevice = self.deviceCopiesFromIndigo[otherDeviceId]
					if sensorId == otherDevice.pluginProps.get('sensorId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
						isError = True
						errorsDict['sensorId'] = "This Hue device is already being controlled by the \"{}\" Indigo device. Choose a different Hue Motion Sensor.".format(otherDevice.name)
						errorsDict['showAlertText'] += errorsDict['sensorId'] + "\n\n"

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			else:
				if valuesDict.get('sensorOffset', False):
					valuesDict['sensorOffset'] = ""
				if valuesDict.get('temperatureScale', False):
					valuesDict['temperatureScale'] = ""
				return (True, self.setDefaultSensorProps(valuesDict, sensor))

		#  -- Hue Motion Sensor (Temperature) --
		elif typeId == "hueMotionTemperatureSensor":
			# Make sure a motion sensor was selected.
			if valuesDict.get('sensorId', "") == "":
				isError = True
				errorsDict['sensorId'] = "Please select a temperature sensor."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			sensorId = valuesDict.get('sensorId', "0")

			# Make sure the device selected is a Hue sensor device.
			#   Get the device info directly from the bridge.
			retCode, sensor, errorsDict =  self.commandToHub_HTTP( hubNumber, "sensors/{}".format(sensorId), errorsDict, errDict1="sensorId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)

			if sensor.get('modelid', "")[0:len(kTemperatureSensorDeviceIDs)] != kTemperatureSensorDeviceIDs:
				isError = True
				errorsDict['sensorId'] = "The selected device is not a temperature sensor. Please select a temperature sensor device."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			# Make sure the sensor ID isn't used by another device.
			for otherDeviceId in self.deviceList:
				if otherDeviceId != deviceId:
					if int(otherDeviceId) not in indigo.devices: continue	# stale deviceList entry
					otherDevice = indigo.devices[int(otherDeviceId)]
					if valuesDict['sensorId'] == otherDevice.pluginProps.get('sensorId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
						isError = True
						errorsDict['sensorId'] = "This Hue device is already being controlled by the \"{}\" Indigo device. Choose a different temperature sensor.".format(otherDevice.name)
						errorsDict['showAlertText'] += errorsDict['sensorId'] + "\n\n"

			# Validate the sensor offset (calibration offset).
			if valuesDict.get('sensorOffset', "") != "":
				try:
					try:	sensorOffset = round(float(valuesDict.get('sensorOffset', 0)), 1)
					except:	sensorOffset = 0.0
					if sensorOffset < -10.0 or sensorOffset > 10.0:
						isError = True
						errorsDict['sensorOffset'] = "The Calibration Offset must be a number between -10 and 10."
						errorsDict['showAlertText'] += errorsDict['sensorOffset'] + "\n\n"
				except ValueError:
					isError = True
					errorsDict['sensorOffset'] = "The Calibration Offset must be a number between -10 and 10."
					errorsDict['showAlertText'] += errorsDict['sensorOffset'] + "\n\n"
				except Exception as e:
					isError = True
					errorsDict['sensorOffset'] = "The Calibration Offset must be a number between -10 and 10. Error: {}  @line#:{}".format(e,sys.exc_info()[2].tb_lineno)
					errorsDict['showAlertText'] += errorsDict['sensorOffset'] + "\n\n"

			# Validate the temperature scale.
			if valuesDict.get('temperatureScale', "") != "":
				try:
					temperatureScale = valuesDict.get('temperatureScale', "c")
				except Exception as e:
					isError = True
					errorsDict['temperatureScale'] = "The Temperature Scale must be either Celsius or Fahrenheit. Error: {}  @line#:{}".format(e,sys.exc_info()[2].tb_lineno)
					errorsDict['showAlertText'] += errorsDict['temperatureScale'] + "\n\n"
			else:
				valuesDict['temperatureScale'] = "c"

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			return (True, self.setDefaultSensorProps(valuesDict, sensor))

		#  -- Hue Motion Sensor (Luminance) --
		elif typeId == "hueMotionLightSensor":
			# Make sure a motion sensor was selected.
			if valuesDict.get('sensorId', "") == "":
				isError = True
				errorsDict['sensorId'] = "Please select a light sensor."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			sensorId = valuesDict['sensorId']

			# Make sure the device selected is a Hue sensor device.
			#   Get the device info directly from the bridge.
			retCode, sensor, errorsDict =  self.commandToHub_HTTP( hubNumber, "sensors/{}".format(sensorId), errorsDict, errDict1="sensorId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)

			if sensor.get('modelid', "")[0:len(kLightSensorDeviceIDs)] != kLightSensorDeviceIDs:
				isError = True
				errorsDict['sensorId'] = "The selected device is not a light sensor. Please select a light sensor device."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			# Make sure the sensor ID isn't used by another device.
			for otherDeviceId in self.deviceList:
				if otherDeviceId != deviceId:
					if otherDeviceId not in indigo.devices: continue	# stale deviceList entry
					otherDevice = indigo.devices[otherDeviceId]
					if valuesDict['sensorId'] == otherDevice.pluginProps.get('sensorId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
						isError = True
						errorsDict['sensorId'] = "This Hue device is already being controlled by the \"{}\" Indigo device. Choose a different light sensor.".format(otherDevice.name)
						errorsDict['showAlertText'] += errorsDict['sensorId'] + "\n\n"

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			else:
				if valuesDict.get('sensorOffset', False):
					valuesDict['sensorOffset'] = ""
				if valuesDict.get('temperatureScale', False):
					valuesDict['temperatureScale'] = ""
				return (True, self.setDefaultSensorProps(valuesDict, sensor))

		#  -- Hue Tap Switch --
		elif typeId == "hueTapSwitch":
			# Make sure a tap switch was selected.
			if valuesDict.get('sensorId', "") == "":
				isError = True
				errorsDict['sensorId'] = "Please select a Hue Tap Switch."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			sensorId = valuesDict['sensorId']

			# Make sure the device selected is a Hue sensor device.
			#   Get the device info directly from the bridge.
			retCode, sensor, errorsDict =  self.commandToHub_HTTP( hubNumber, "sensors/{}".format(sensorId), errorsDict, errDict1="sensorId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)

			# Make sure the sensor ID isn't used by another device.
			for otherDeviceId in self.deviceList:
				if otherDeviceId != deviceId:
					if otherDeviceId not in indigo.devices: continue	# stale deviceList entry
					otherDevice = indigo.devices[otherDeviceId]
					if sensorId == otherDevice.pluginProps.get('sensorId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
						otherDevice = indigo.devices[otherDeviceId]
						isError = True
						errorsDict['sensorId'] = "This Hue device is already being controlled by the \"{}\" Indigo device. Choose a different Hue Tap Switch.".format(otherDevice.name)
						errorsDict['showAlertText'] += errorsDict['sensorId'] + "\n\n"

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			return True,  self.setDefaultSensorProps(valuesDict, sensor)

		#  -- Hue Dimmer Switch --
		elif typeId == "hueDimmerSwitch":
			# Make sure a dimmer switch was selected.
			if valuesDict.get('sensorId', "") == "":
				isError = True
				errorsDict['sensorId'] = "Please select a Hue Dimmer Switch."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			sensorId = valuesDict['sensorId']

			# Make sure the device selected is a Hue sensor device.
			#   Get the device info directly from the bridge.
			retCode, sensor, errorsDict =  self.commandToHub_HTTP( hubNumber, "sensors/{}".format(sensorId), errorsDict, errDict1="sensorId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)

			# Make sure the sensor ID isn't used by another device.
			for otherDeviceId in copy.copy(self.deviceList):
				if otherDeviceId != deviceId:
					if otherDeviceId not in indigo.devices:
						del self.deviceList[otherDeviceId]
						continue
					otherDevice = indigo.devices[otherDeviceId]
					if sensorId == otherDevice.pluginProps.get('sensorId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
						otherDevice = indigo.devices[otherDeviceId]
						isError = True
						errorsDict['sensorId'] = "This Hue device is already being controlled by the \"{}\" Indigo device. Choose a different Hue Dimmer Switch.".format(otherDevice.name)
						errorsDict['showAlertText'] += errorsDict['sensorId'] + "\n\n"

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			return True,  self.setDefaultSensorProps(valuesDict, sensor)

		#  -- Hue Smart Button --
		elif typeId == "hueSmartButton":
			# Make sure a smart button was selected.
			if valuesDict.get('sensorId', "") == "":
				isError = True
				errorsDict['sensorId'] = "Please select a Hue Smart Button."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			sensorId = valuesDict['sensorId']

			# Make sure the device selected is a Hue sensor device.
			#   Get the device info directly from the bridge.
			retCode, sensor, errorsDict =  self.commandToHub_HTTP( hubNumber, "sensors/{}".format(sensorId), errorsDict, errDict1="sensorId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)

			# Make sure the sensor ID isn't used by another device.
			for otherDeviceId in self.deviceList:
				if otherDeviceId != deviceId:
					if otherDeviceId not in indigo.devices: continue	# stale deviceList entry
					otherDevice = indigo.devices[otherDeviceId]
					if sensorId == otherDevice.pluginProps.get('sensorId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
						otherDevice = indigo.devices[otherDeviceId]
						isError = True
						errorsDict['sensorId'] = "This Hue device is already being controlled by the \"{}\" Indigo device. Choose a different Hue Smart Button.".format(otherDevice.name)
						errorsDict['showAlertText'] += errorsDict['sensorId'] + "\n\n"

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			return True,  self.setDefaultSensorProps(valuesDict, sensor)

		#  -- Hue Wall Switch Module --
		elif typeId == "hueWallSwitchModule":
			# Make sure a smart button was selected.
			if valuesDict.get('sensorId', "") == "":
				isError = True
				errorsDict['sensorId'] = "Please select a Hue Wall Switch Module."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			sensorId = valuesDict['sensorId']

			# Make sure the device selected is a Hue sensor device.
			#   Get the device info directly from the bridge.
			retCode, sensor, errorsDict =  self.commandToHub_HTTP( hubNumber, "sensors/{}".format(sensorId), errorsDict, errDict1="sensorId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)

			# Make sure the sensor ID isn't used by another device.
			for otherDeviceId in self.deviceList:
				if otherDeviceId != deviceId:
					if otherDeviceId not in indigo.devices: continue	# stale deviceList entry
					otherDevice = indigo.devices[otherDeviceId]
					if sensorId == otherDevice.pluginProps.get('sensorId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
						otherDevice = indigo.devices[otherDeviceId]
						isError = True
						errorsDict['sensorId'] = "This Hue device is already being controlled by the \"{}\" Indigo device. Choose a different Hue Wall Switch Module.".format(otherDevice.name)
						errorsDict['showAlertText'] += errorsDict['sensorId'] + "\n\n"

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			else:
				valuesDict['deviceMode'] = sensor.get('devicemode', "")
				return True,  self.setDefaultSensorProps(valuesDict, sensor)

		#  -- Run Less Wire or Niko Switch --
		elif typeId == "runLessWireSwitch":
			# Make sure a Run Less Wire or Niko switch was selected.
			if valuesDict.get('sensorId', "") == "":
				isError = True
				errorsDict['sensorId'] = "Please select a Run Less Wire or Niko Switch."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			sensorId = valuesDict['sensorId']

			# Make sure the device selected is a Hue sensor device.
			#   Get the device info directly from the bridge.
			retCode, sensor, errorsDict =  self.commandToHub_HTTP( hubNumber, "sensors/{}".format(sensorId), errorsDict, errDict1="sensorId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)

			# Make sure the sensor ID isn't used by another device.
			for otherDeviceId in self.deviceList:
				if otherDeviceId != deviceId:
					if otherDeviceId not in indigo.devices: continue	# stale deviceList entry
					otherDevice = indigo.devices[otherDeviceId]
					if sensorId == otherDevice.pluginProps.get('sensorId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
						otherDevice = indigo.devices[otherDeviceId]
						isError = True
						errorsDict['sensorId'] = "This Hue connected device is already being controlled by the \"{}\" Indigo device. Choose a different Run Less Wire Switch.".format(otherDevice.name)
						errorsDict['showAlertText'] += errorsDict['sensorId'] + "\n\n"

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			self.hubNumberSelected = ""
			return (True, self.setDefaultSensorProps(valuesDict, sensor))


		#  -- hueRotaryWallRing --
		elif typeId == "hueRotaryWallRing":
			#
			if valuesDict.get('sensorId', "") == "":
				isError = True
				errorsDict['sensorId'] = "Please select a Rotary Wall Ring."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			sensorId = valuesDict['sensorId']

			# Make sure the device selected is a Hue sensor device.
			#   Get the device info directly from the bridge.
			retCode, sensor, errorsDict =  self.commandToHub_HTTP( hubNumber, "sensors/{}".format(sensorId), errorsDict, errDict1="sensorId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)

			# Make sure the sensor ID isn't used by another device.
			for otherDeviceId in self.deviceList:
				if otherDeviceId != deviceId:
					if otherDeviceId not in indigo.devices: continue	# stale deviceList entry
					otherDevice = indigo.devices[otherDeviceId]
					if sensorId == otherDevice.pluginProps.get('sensorId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
						otherDevice = indigo.devices[otherDeviceId]
						isError = True
						errorsDict['sensorId'] = "This Hue connected device is already being controlled by the \"{}\" Indigo device. Choose a different Rotary Wall Ring.".format(otherDevice.name)
						errorsDict['showAlertText'] += errorsDict['sensorId'] + "\n\n"

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			self.hubNumberSelected = ""
			return (True, self.setDefaultSensorProps(valuesDict, sensor))

		#  -- hueRotaryWallRing --
		elif typeId == "hueRotaryWallSwitches":
			#
			if valuesDict.get('sensorId', "") == "":
				isError = True
				errorsDict['sensorId'] = "Please select a Rotary Wall ring - Switch."
				errorsDict['showAlertText'] += errorsDict['sensorId']
				return (False, valuesDict, errorsDict)

			sensorId = valuesDict['sensorId']

			# Make sure the device selected is a Hue sensor device.
			#   Get the device info directly from the bridge.
			retCode, sensor, errorsDict =  self.commandToHub_HTTP( hubNumber, "sensors/{}".format(sensorId), errorsDict, errDict1="sensorId", errDict2="showAlertText")
			if not retCode:
				return (False, valuesDict, errorsDict)

			# Make sure the sensor ID isn't used by another device.
			for otherDeviceId in self.deviceList:
				if otherDeviceId != deviceId:
					if otherDeviceId not in indigo.devices: continue	# stale deviceList entry
					otherDevice = indigo.devices[otherDeviceId]
					if sensorId == otherDevice.pluginProps.get('sensorId', 0) and hubNumber == otherDevice.states.get('bridge', "0"):
						isError = True
						errorsDict['sensorId'] = "This Hue connected device is already being controlled by the \"{}\" Indigo device. Choose a different Rotary Wall Ring-Switch.".format(otherDevice.name)
						errorsDict['showAlertText'] += errorsDict['sensorId'] + "\n\n"

			# Show errors if there are any.
			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

			self.hubNumberSelected = ""
			return (True, self.setDefaultSensorProps(valuesDict, sensor))


		else:
			isError = True
			errorsDict['showAlertText'] = "No compatible device type was selected. Please cancel the device setup and try selecting the device type again."
			errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
			self.indiLOG.log(40, errorsDict['showAlertText'])
			return (False, valuesDict, errorsDict)


	# Closed Device Configuration.
	########################################
	def closedDeviceConfigUi(self, valuesDict, userCancelled, typeId, deviceId):
		"""
		Rebuild the Indigo device after the configuration dialog is closed if the user did not cancel.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    userCancelled (bool): True if the user cancelled the dialog
		    typeId (str): the device or action type identifier string
		    deviceId (int): the Indigo device ID

		Returns:
		    None
		"""
		if self.decideMyLog("Starting"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting closedDeviceConfigUi.  valuesDict: {}, userCancelled: {}, typeId: {}, deviceId: {}".format(valuesDict, userCancelled, typeId, deviceId))
		# If the user didn't cancel the changes, take any needed actions as a result of the changes made.
		if not userCancelled:
			# Configuration was saved.  Rebuild the device if needed.
			device = indigo.devices[deviceId]
			self.rebuildDevice(device, vd=valuesDict)


	# Validate Action Configuration.
	########################################
	def validateActionConfigUi(self, valuesDict, typeId, deviceId):
		"""
		Validate action configuration UI, checking bridge pairing and specific action type parameters.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str): the device or action type identifier string
		    deviceId (int): the Indigo device ID

		Returns:
		    tuple: (bool success, indigo.Dict valuesDict) or (False, valuesDict, errorsDict) on error
		"""
		if self.decideMyLog("Starting"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting validateActionConfigUi.  valuesDict: {}, typeId: {}, deviceId: {}".format(valuesDict,  typeId, deviceId))
		hubNumber = "0"
		isError = False
		errorsDict = indigo.Dict()
		errorsDict['showAlertText'] = ""
		descString = ""

		if typeId.find("V2") > 3 or typeId in [ "activateScene", "actionEnableDisableSensor"]: return True, valuesDict



		if deviceId == 0:
			device = None
			modelId = 0
			# not used:   type = 0
			if "hubNumber" in valuesDict: hubNumber = valuesDict['hubNumber']
		else:
			device = indigo.devices[deviceId]
			modelId = device.states.get('modelId', False)
			# not used:   type = device.pluginProps.get('type', False)
			hubNumber = device.states.get('bridge', "0")

		if hubNumber not in self.allV1Data:
			errorsDict = indigo.Dict()
			errorsDict['showAlertText'] = "bridge# in device not in hue bridge dict {}".format(hubNumber)
			return (False, valuesDict, errorsDict)

		theId, theType = self.getDeviceIdAndType(device)
		if theId is None: return (False, valuesDict, errorsDict)


		# Make sure we're still paired with the Hue bridge.
		if not self.paired[hubNumber]:
			isError = True
			errorsDict['device'] = "Not currently paired with the Hue bridge. Use the Configure... option in the Plugins -> Hue Lights menu to pair with the Hue bridge first."
			errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"
			return (False, valuesDict, errorsDict)

		### RECALL HUE SCENE ###
		if typeId == "recallScene":
			descString = "recall hue scene"
			sceneId = valuesDict.get('sceneId', "")
			userId = valuesDict.get('userId', "")
			groupId = valuesDict.get('groupId', "")
			sceneLights = self.sceneLightsListGenerator("", valuesDict, typeId, deviceId)

			if sceneId != "":
				sceneName = self.allV1Data[hubNumber]['scenes'][sceneId]['name']
				descString += " " + sceneName
			else:
				isError = True
				errorsDict['sceneId'] = "A Scene must be selected."
				errorsDict['showAlertText'] += errorsDict['sceneId'] + "\n\n"

			if userId != "":
				if userId != "all":
					if userId in self.allV1Data[hubNumber]['users'] :
						userName = self.allV1Data[hubNumber]['users'][userId]['name'].replace("#", " app on ")
					else:
						userName = "(a removed scene creator)"
					descString += " from " + userName
				else:
					if sceneId != "":
						userId = self.allV1Data[hubNumber]['scenes'][sceneId]['owner']
						if userId in self.allV1Data[hubNumber]['users'] :
							userName = self.allV1Data[hubNumber]['users'][userId]['name'].replace("#", " app on ")
						else:
							userName = "(a removed scene creator)"
						descString += " from " + userName
			else:
				isError = True
				errorsDict['userId'] = "A Scene Creator must be selected."
				errorsDict['showAlertText'] += errorsDict['userId'] + "\n\n"

			if groupId != "":
				if groupId == "0":
					groupName = "All Hue Lights"
					descString += " for " + groupName
				else:
					groupName = self.allV1Data[hubNumber]['groups'][groupId]['name']
					descString += " for the " + groupName + " hue group"
			else:
				isError = True
				errorsDict['groupId'] = "A Group must be selected."
				errorsDict['showAlertText'] += errorsDict['groupId'] + "\n\n"

			if len(sceneLights) < 1:
				isError = True
				errorsDict['sceneLights'] = "The selected Scene and Group Limit combination will prevent any lights from changing when this scene is recalled. Change the Scene or Group Limit selection and make sure at least 1 light is listed in the Lights Affected list."
				errorsDict['showAlertText'] += errorsDict['sceneLights'] + "\n\n"

			if isError:
				errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
				return (False, valuesDict, errorsDict)

		### SET BRIGHTNESS WITH RAMP RATE ###
		elif typeId == "setBrightness":
			brightnessSource = valuesDict.get('brightnessSource', False)
			brightness = valuesDict.get('brightness', False)
			brightnessVarId = valuesDict.get('brightnessVariable', False)
			brightnessDevId = valuesDict.get('brightnessDevice', False)
			useRateVariable = valuesDict.get('useRateVariable', False)
			rate = valuesDict.get('rate', False)
			rateVarId = valuesDict.get('rateVariable', False)

			# First make sure this is a Hue device and not an attribute controller.
			if theType == "hueAttributeController":
				isError = True
				errorsDict['device'] = "This action cannot be applied to Hue Device Attribute Controllers. Please cancel the configuration dialog and select a Hue device to control."
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"
			# If it is a valid device, check everything else.
			elif not brightnessSource:
				isError = True
				errorsDict['brightnessSource'] = "Please specify a Brightness Source."
				errorsDict['showAlertText'] += errorsDict['brightnessSource'] + "\n\n"
			elif brightnessSource == "custom":
				if not brightness:
					isError = True
					errorsDict['brightness'] = "Please specify a brightness level."
					errorsDict['showAlertText'] += errorsDict['brightness'] + "\n\n"
				else:
					try:
						brightness = int(brightness)
						if brightness < 0 or brightness > 100:
							isError = True
							errorsDict['brightness'] = "Brightness levels must be a number between 0 and 100."
							errorsDict['showAlertText'] += errorsDict['brightness'] + "\n\n"
					except ValueError:
						isError = True
						errorsDict['brightness'] = "Brightness levels must be a number between 0 and 100."
						errorsDict['showAlertText'] += errorsDict['brightness'] + "\n\n"
				descString += "set brightness of {} to {}%".format(device.name, brightness)
			elif brightnessSource == "variable":
				if not brightnessVarId:
					isError = True
					errorsDict['brightnessVariable'] = "Please specify a variable to use for brightness level."
					errorsDict['showAlertText'] += errorsDict['brightnessVariable'] + "\n\n"
				else:
					try:
						brightnessVar = indigo.variables[int(brightnessVarId)]
						descString += "set brightness of {} to value in variable{}".format( device.name , brightnessVar.name)
					except IndexError:
						isError = True
						errorsDict['brightnessVariable'] = "The specified variable does not exist in the Indigo database. Please choose a different variable."
						errorsDict['showAlertText'] += errorsDict['brightnessVariable'] + "\n\n"
			elif brightnessSource == "dimmer":
				if not brightnessDevId:
					isError = True
					errorsDict['brightnessDevice'] = "Please specify a dimmer device to use as the source for brightness level."
					errorsDict['showAlertText'] += errorsDict['brightnessDevice'] + "\n\n"
				else:
					try:
						brightnessDev = indigo.devices[int(brightnessDevId)]
						if brightnessDev.id == device.id:
							isError = True
							errorsDict['brightnessDevice'] = "You cannot select the same dimmer as the one for which you're setting the brightness."
							errorsDict['showAlertText'] += errorsDict['brightnessDevice'] + "\n\n"
						else:
							descString += "set brightness of {} to current brightness of \"{}\"".format( device.name , brightnessDev.name)
					except IndexError:
						isError = True
						errorsDict['brightnessDevice'] = "The specified device does not exist in the Indigo database. Please choose a different device."
						errorsDict['showAlertText'] += errorsDict['brightnessDevice'] + "\n\n"

			if not useRateVariable:
				if str(rate).lower() == "false":
					rate = 0
				elif str(rate).lower() == "true":
					rate = 1
				else:
					try:
						rate = round(float(rate), 1)
						if rate < 0 or rate > 540:
							isError = True
							errorsDict['rate'] = "Ramp Rate times must be between 0 and 540 seconds."
							errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
					except ValueError:
						isError = True
						errorsDict['rate'] = "Ramp Rates must be between 0 and 540 seconds and cannot contain non-numeric characters."
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
				descString += " using ramp rate {} sec".format(rate)
			else:
				if not rateVarId:
					isError = True
					errorsDict['rateVariable'] = "Please select a variable to use for the ramp rate."
					errorsDict['showAlertText'] += errorsDict['rateVariable'] + "\n\n"
				else:
					try:
						rateVar = indigo.variables[int(rateVarId)]
						descString += " using ramp rate in variable \"{}\"".format(rateVar.name)
					except IndexError:
						isError = True
						errorsDict['rateVariable'] = "The specified variable does not exist in the Indigo database. Please choose a different variable."
						errorsDict['showAlertText'] += errorsDict['rateVariable'] + "\n\n"

		### SET RGB LEVELS ###
		elif typeId == "setRGB":
			# Check the RGB values.
			red = valuesDict.get('red', 0)
			if red == "":
				red = 0
				valuesDict['red'] = red
			green = valuesDict.get('green', 0)
			if green == "":
				green = 0
				valuesDict['green'] = green
			blue = valuesDict.get('blue', 0)
			if blue == "":
				blue = 0
				valuesDict['blue'] = blue
			useRateVariable = valuesDict.get('useRateVariable', False)
			rateVariable = valuesDict.get('rateVariable', "")
			rampRate = valuesDict.get('rate', "")

			# First make sure this is a Hue device and not an attribute controller.
			if theType == "hueAttributeController":
				isError = True
				errorsDict['device'] = "This action cannot be applied to Hue Device Attribute Controllers. Please cancel the configuration dialog and select a Hue device to control."
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"
			# If it is a valid device, check everything else.
			# Make sure this device can handle color.
			elif not device.pluginProps.get('SupportsRGB', False):
				isError = True
				errorsDict['device'] = "The \"{}\" device does not support color. Choose a different device.".format(device.name)
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"

			# Validate red value.
			try:
				red = int(red)
				if (red < 0) or (red > 255):
					isError = True
					errorsDict['red'] = "Red values must be a whole number between 0 and 255."
					errorsDict['showAlertText'] += errorsDict['red'] + "\n\n"
			except ValueError:
				isError = True
				errorsDict['red'] = "Red values must be a whole number between 0 and 255."
				errorsDict['showAlertText'] += errorsDict['red'] + "\n\n"
			except Exception as e:
				isError = True
				errorsDict['red'] = "Invalid Red value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
				errorsDict['showAlertText'] += errorsDict['red'] + "\n\n"

			# Validate green value.
			try:
				green = int(green)
				if (green < 0) or (green > 255):
					isError = True
					errorsDict['green'] = "Green values must be a whole number between 0 and 255."
					errorsDict['showAlertText'] += errorsDict['green'] + "\n\n"
			except ValueError:
				isError = True
				errorsDict['green'] = "Green values must be a whole number between 0 and 255."
				errorsDict['showAlertText'] += errorsDict['green'] + "\n\n"
			except Exception as e:
				isError = True
				errorsDict['green'] = "Invalid Green value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
				errorsDict['showAlertText'] += errorsDict['green'] + "\n\n"

			# Validate blue value.
			try:
				blue = int(blue)
				if (blue < 0) or (blue > 255):
					isError = True
					errorsDict['blue'] = "Blue values must be a whole number between 0 and 255."
					errorsDict['showAlertText'] += errorsDict['blue'] + "\n\n"
			except ValueError:
				isError = True
				errorsDict['blue'] = "Blue values must be a whole number between 0 and 255."
				errorsDict['showAlertText'] += errorsDict['blue'] + "\n\n"
			except Exception as e:
				isError = True
				errorsDict['blue'] = "Invalid Blue value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
				errorsDict['showAlertText'] += errorsDict['blue'] + "\n\n"

			# Validate Ramp Rate.
			if not useRateVariable:
				# User entered a ramp rate value.
				if len(rampRate) > 0:
					try:
						rampRate = float(rampRate)
						if (rampRate < 0) or (rampRate > 540):
							isError = True
							errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
							errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
					except ValueError:
						isError = True
						errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
					except Exception as e:
						isError = True
						errorsDict['rate'] = "Invalid Ramp Rate value: {}  @line#:{}".format(e,sys.exc_info()[2].tb_lineno)
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
			else:
				# User specified that they'd select a variable as the ramp rate source.
				# Make sure they actually selected one.
				if rateVariable == "":
					isError = True
					errorsDict['rateVariable'] = "No variable was selected. Please select an Indigo variable as the ramp rate source."
					errorsDict['showAlertText'] += errorsDict['rateVariable'] + "\n\n"
				else:
					# Since a variable ID was given, convert it to an integer.
					rateVariable = int(rateVariable)

			if not isError:
				descString += "set hue device:\"{}\"  RGB levels to {}, {}, {}".format(device.name, red, green, blue)
				if useRateVariable :
					descString += " using ramp rate in variable \"{}\".".format(indigo.variables[rateVariable].name)
				else:
					if len(valuesDict.get('rate', "")) > 0:
						descString += " with ramp rate {} sec".format(rampRate)

		### SET HSB ###
		elif typeId == "setHSB":
			# Check the HSB values.
			hue = valuesDict.get('hue', 0)
			if hue == "":
				hue = 0
				valuesDict['hue'] = hue
			saturation = valuesDict.get('saturation', 100)
			if saturation == "":
				saturation = 100
				valuesDict['saturation'] = saturation
			brightnessSource = valuesDict.get('brightnessSource', "custom")
			brightnessVariable = valuesDict.get('brightnessVariable', "")
			brightnessDevice = valuesDict.get('brightnessDevice', "")
			if brightnessSource == "":
				brightnessSource = "custom"
				valuesDict['brightnessSource'] = brightnessSource
			brightness = valuesDict.get('brightness', "")
			if brightness == "":
				brightness = device.states['brightnessLevel']
				valuesDict['brightness'] = brightness
			useRateVariable = valuesDict.get('useRateVariable', False)
			rateVariable = valuesDict.get('rateVariable', "")
			rampRate = valuesDict.get('rate', "")

			# First make sure this is a Hue device and not an attribute controller.
			if theType == "hueAttributeController":
				isError = True
				errorsDict['device'] = "This action cannot be applied to Hue Device Attribute Controllers. Please cancel the configuration dialog and select a Hue device to control."
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"
			# If it is a valid device, check everything else.
			# Make sure this device can handle color.
			elif not device.pluginProps.get('SupportsRGB', False):
				isError = True
				errorsDict['device'] = "The \"{}\" device does not support color. Choose a different device.".format(device.name)
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"

			# Validate hue value.
			try:
				hue = int(hue)
				if (hue < 0) or (hue > 360):
					isError = True
					errorsDict['hue'] = "Hue values must be a whole number between 0 and 360 degrees."
					errorsDict['showAlertText'] += errorsDict['hue'] + "\n\n"
			except ValueError:
				isError = True
				errorsDict['hue'] = "Hue values must be a whole number between 0 and 360 degrees."
				errorsDict['showAlertText'] += errorsDict['hue'] + "\n\n"
			except Exception as e:
				isError = True
				errorsDict['hue'] = "Invalid Hue value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
				errorsDict['showAlertText'] += errorsDict['hue'] + "\n\n"

			# Validate saturation value.
			try:
				saturation = int(saturation)
				if (saturation < 0) or (saturation > 100):
					isError = True
					errorsDict['saturation'] = "Saturation values must be a whole number between 0 and 100 percent."
					errorsDict['showAlertText'] += errorsDict['saturation'] + "\n\n"
			except ValueError:
				isError = True
				errorsDict['saturation'] = "Saturation values must be a whole number between 0 and 100 percent."
				errorsDict['showAlertText'] += errorsDict['saturation'] + "\n\n"
			except Exception as e:
				isError = True
				errorsDict['saturation'] = "Invalid Saturation value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
				errorsDict['showAlertText'] += errorsDict['saturation'] + "\n\n"

			# Validate the brightness value.
			if brightnessSource == "custom":
				try:
					brightness = int(brightness)
					if (brightness < 0) or (brightness > 100):
						isError = True
						errorsDict['brightness'] = "Brightness values must be a whole number between 0 and 100 percent."
						errorsDict['showAlertText'] += errorsDict['brightness'] + "\n\n"
				except ValueError:
					isError = True
					errorsDict['brightness'] = "Brightness values must be a whole number between 0 and 100 percent."
					errorsDict['showAlertText'] += errorsDict['brightness'] + "\n\n"
				except Exception as e:
					isError = True
					errorsDict['brightness'] = "Invalid Brightness value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
					errorsDict['showAlertText'] += errorsDict['brightness'] + "\n\n"
			elif brightnessSource == "variable":
				# Make sure the variable selection is valid.
				if brightnessVariable == "":
					isError = True
					errorsDict['brightnessVariable'] = "No source variable selected. Please select an Indigo variable from the list."
					errorsDict['showAlertText'] += errorsDict['brightnessVariable'] + "\n\n"
				else:
					# Since a variable ID was given, convert it to an integer.
					brightnessVariable = int(brightnessVariable)
			elif brightnessSource == "dimmer":
				# Make sure the device selection is valid.
				if brightnessDevice == "":
					isError = True
					errorsDict['brightnessDevice'] = "No source device selected. Please select an Indigo dimmer device from the list."
					errorsDict['showAlertText'] += errorsDict['brightnessDevice'] + "\n\n"
				else:
					# Since a device ID was given, convert it to an integer.
					brightnessDevice = int(brightnessDevice)

			# Validate Ramp Rate.
			if not useRateVariable:
				# User entered a ramp rate value.
				if len(rampRate) > 0:
					try:
						rampRate = float(rampRate)
						if (rampRate < 0) or (rampRate > 540):
							isError = True
							errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
							errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
					except ValueError:
						isError = True
						errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
					except Exception as e:
						isError = True
						errorsDict['rate'] = "Invalid Ramp Rate value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
			else:
				# User specified that they'd select a variable as the ramp rate source.
				# Make sure they actually selected one.
				if rateVariable == "":
					isError = True
					errorsDict['rateVariable'] = "No variable was selected. Please select an Indigo variable as the ramp rate source."
					errorsDict['showAlertText'] += errorsDict['rateVariable'] + "\n\n"
				else:
					# Since a variable ID was given, convert it to an integer.
					rateVariable = int(rateVariable)

			if not isError:
				descString += "set hue device:\"{}\"  hue to {}, saturation to {}  and brightness to".format(device.name, hue, saturation)
				if brightnessSource == "custom":
					descString += "{}".format(brightness)
				elif brightnessSource == "variable":
					descString += " value in variable \"{}\"".format(indigo.variables[brightnessVariable].name)
				elif brightnessSource == "dimmer":
					descString += " brightness of device \"{}\"".format(indigo.devices[brightnessDevice].name)

				if useRateVariable :
					descString += " using ramp rate in variable \"{}\".".format(indigo.variables[rateVariable].name )
				else:
					if len(valuesDict.get('rate', "")) > 0:
						descString += " with ramp rate {} sec".format(rampRate)

		### SET xyY ###
		elif typeId == "setXYY":
			# Check the xyY values.
			colorX = valuesDict.get('xyy_x', 0.0)
			if colorX == "":
				colorX = 0
				valuesDict['xyy_x'] = colorX
			colorY = valuesDict.get('xyy_y', 0.0)
			if colorY == "":
				colorY = 0
				valuesDict['xyy_y'] = colorY
			brightness = valuesDict.get('xyy_Y', 0)
			if brightness == "":
				brightness = float(device.states['brightnessLevel']) / 100.0
				valuesDict['xyy_Y'] = brightness
			useRateVariable = valuesDict.get('useRateVariable', False)
			rateVariable = valuesDict.get('rateVariable', "")
			rampRate = valuesDict.get('rate', "")

			# First make sure this is a Hue device and not an attribute controller.
			if theType == "hueAttributeController":
				isError = True
				errorsDict['device'] = "This action cannot be applied to Hue Device Attribute Controllers. Please cancel the configuration dialog and select a Hue device to control."
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"
			# If it is a valid device, check everything else.
			# Make sure this device can handle color.
			elif not device.pluginProps.get('SupportsRGB', False):
				isError = True
				errorsDict['device'] = "The \"{}\" device does not support color. Choose a different device.".format(device.name)
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"

			# Validate x chromatisity value.
			try:
				colorX = float(colorX)
				if (colorX < 0.0) or (colorX > 1.0):
					isError = True
					errorsDict['xyy_x'] = "x Chromatisety values must be a number between 0 and 1.0."
					errorsDict['showAlertText'] += errorsDict['xyy_x'] + "\n\n"
			except ValueError:
				isError = True
				errorsDict['xyy_x'] = "x Chromatisety values must be a number between 0 and 1.0."
				errorsDict['showAlertText'] += errorsDict['xyy_x'] + "\n\n"
			except Exception as e:
				isError = True
				errorsDict['xyy_x'] = "Invalid x Chromatisety value: {}  @line#:{}".format(e,sys.exc_info()[2].tb_lineno)
				errorsDict['showAlertText'] += errorsDict['xyy_x'] + "\n\n"

			# Validate y chromatisity value.
			try:
				colorY = float(colorY)
				if (colorY < 0) or (colorY > 1):
					isError = True
					errorsDict['xyy_y'] = "y Chromatisety values must be a number between 0 and 1.0."
					errorsDict['showAlertText'] += errorsDict['xyy_y'] + "\n\n"
			except ValueError:
				isError = True
				errorsDict['xyy_y'] = "y Chromatisety values must be a number between 0 and 1.0."
				errorsDict['showAlertText'] += errorsDict['xyy_y'] + "\n\n"
			except Exception as e:
				isError = True
				errorsDict['xyy_y'] = "Invalid y Chromatisety value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
				errorsDict['showAlertText'] += errorsDict['xyy_y'] + "\n\n"

			# Validate Y luminosity value.
			try:
				brightness = float(brightness)
				if (brightness < 0) or (brightness > 1):
					isError = True
					errorsDict['xyy_Y'] = "Y Luminosity values must be a number between 0 and 1.0."
					errorsDict['showAlertText'] += errorsDict['xyy_Y'] + "\n\n"
			except ValueError:
				isError = True
				errorsDict['xyy_Y'] = "Y Luminosity values must be a number between 0 and 1.0."
				errorsDict['showAlertText'] += errorsDict['xyy_Y'] + "\n\n"
			except Exception as e:
				isError = True
				errorsDict['xyy_Y'] = "Invalid Y Luminosity value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
				errorsDict['showAlertText'] += errorsDict['xyy_Y'] + "\n\n"

			# Validate Ramp Rate.
			if not useRateVariable:
				# User entered a ramp rate value.
				if len(rampRate) > 0:
					try:
						rampRate = float(rampRate)
						if (rampRate < 0) or (rampRate > 540):
							isError = True
							errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
							errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
					except ValueError:
						isError = True
						errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
					except Exception as e:
						isError = True
						errorsDict['rate'] = "Invalid Ramp Rate value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
			else:
				# User specified that they'd select a variable as the ramp rate source.
				# Make sure they actually selected one.
				if rateVariable == "":
					isError = True
					errorsDict['rateVariable'] = "No variable was selected. Please select an Indigo variable as the ramp rate source."
					errorsDict['showAlertText'] += errorsDict['rateVariable'] + "\n\n"
				else:
					# Since a variable ID was given, convert it to an integer.
					rateVariable = int(rateVariable)

			if not isError:
				descString += "set hue device:\"{}\"  xyY chromatisety to {}, {}, {}".format(device.name, colorX, colorY, brightness)
				if useRateVariable :
					descString += " using ramp rate in variable \"{}\".".format(indigo.variables[rateVariable].name)
				else:
					if len(valuesDict.get('rate', "")) > 0:
						descString += " with ramp rate {} sec".format(rampRate)

		### SET COLOR TEMPERATURE ###
		elif typeId == "setCT":
			# Check the Color Temperature values.
			preset = valuesDict.get('preset', False)
			# The "preset" designation is referred to as a "color recipe" by Phillips.
			if preset == "":
				preset = "relax"	# The "relax" recipe is the first in the list, so use it as default.
				valuesDict['preset'] = preset
			temperatureSource = valuesDict.get('temperatureSource', "custom")
			temperatureVariable = valuesDict.get('temperatureVariable', "")
			if temperatureSource == "":
				temperatureSource = "custom"
				valuesDict['temperatureSource'] = temperatureSource
			temperature = valuesDict.get('temperature', "")
			if temperature == "":
				temperature = 2800
				valuesDict['temperature'] = temperature
			brightnessSource = valuesDict.get('brightnessSource', "custom")
			brightnessVariable = valuesDict.get('brightnessVariable', "")
			brightnessDevice = valuesDict.get('brightnessDevice', "")
			if brightnessSource == "":
				brightnessSource = "custom"
				valuesDict['brightnessSource'] = brightnessSource
			brightness = valuesDict.get('brightness', "")
			if brightness == "":
				brightness = device.states['brightnessLevel']
				valuesDict['brightness'] = brightness
			useRateVariable = valuesDict.get('useRateVariable', False)
			rateVariable = valuesDict.get('rateVariable', "")
			rampRate = valuesDict.get('rate', "")

			# First make sure this is a Hue device and not an attribute controller.
			if theType== "hueAttributeController":
				isError = True
				errorsDict['device'] = "This action cannot be applied to Hue Device Attribute Controllers. Please cancel the configuration dialog and select a Hue device to control."
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"
			# If it is a valid device, check everything else.
			# Make sure this device can handle color temperature changes.
			elif not device.pluginProps.get('SupportsWhiteTemperature', False):
				isError = True
				errorsDict['device'] = "The \"{}\" device does not support variable color temperature. Choose a different device." .format(device.name)
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"

			# Validate that a Preset Color Recipe item or Custom was selected.
			if not preset:
				isError = True
				errorsDict['preset'] = "Please select an item from the Preset Color Recipe menu."
				errorsDict['showAlertText'] += errorsDict['preset'] + "\n\n"
			elif preset == "custom":
				# Custom temperature and brightness.
				# Validate the temperature value.
				if temperatureSource == "custom":
					try:
						temperature = int(temperature)
						if (temperature < 2000) or (temperature > 6500):
							isError = True
							errorsDict['temperature'] = "Color Temperature values must be a whole number between 2000 and 6500 Kelvin."
							errorsDict['showAlertText'] += errorsDict['temperature'] + "\n\n"
					except ValueError:
						isError = True
						errorsDict['temperature'] = "Color Temperature values must be a whole number between 2000 and 6500 Kelvin."
						errorsDict['showAlertText'] += errorsDict['temperature'] + "\n\n"
					except Exception as e:
						isError = True
						errorsDict['temperature'] = "Invalid Color Temperature value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
						errorsDict['showAlertText'] += errorsDict['temperature'] + "\n\n"
				elif temperatureSource == "variable":
					# Make sure the variable selection is valid.
					if temperatureVariable == "":
						isError = True
						errorsDict['temperatureVariable'] = "No source variable selected. Please select an Indigo variable from the list."
						errorsDict['showAlertText'] += errorsDict['temperatureVariable'] + "\n\n"
					else:
						# Since a variable ID was given, convert it to an integer.
						temperatureVariable = int(temperatureVariable)
				# Validate the brightness value.
				if brightnessSource == "custom":
					try:
						brightness = int(brightness)
						if (brightness < 0) or (brightness > 100):
							isError = True
							errorsDict['brightness'] = "Brightness values must be a whole number between 0 and 100 percent."
							errorsDict['showAlertText'] += errorsDict['brightness'] + "\n\n"
					except ValueError:
						isError = True
						errorsDict['brightness'] = "Brightness values must be a whole number between 0 and 100 percent."
						errorsDict['showAlertText'] += errorsDict['brightness'] + "\n\n"
					except Exception as e:
						isError = True
						errorsDict['brightness'] = "Invalid Brightness value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
						errorsDict['showAlertText'] += errorsDict['brightness'] + "\n\n"
				elif brightnessSource == "variable":
					# Make sure the variable selection is valid.
					if brightnessVariable == "":
						isError = True
						errorsDict['brightnessVariable'] = "No source variable selected. Please select an Indigo variable from the list."
						errorsDict['showAlertText'] += errorsDict['brightnessVariable'] + "\n\n"
					else:
						# Since a variable ID was given, convert it to an integer.
						brightnessVariable = int(brightnessVariable)
				elif brightnessSource == "dimmer":
					# Make sure the device selection is valid.
					if brightnessDevice == "":
						isError = True
						errorsDict['brightnessDevice'] = "No source device selected. Please select an Indigo dimmer device from the list."
						errorsDict['showAlertText'] += errorsDict['brightnessDevice'] + "\n\n"
					else:
						# Since a device ID was given, convert it to an integer.
						brightnessDevice = int(brightnessDevice)
			# Validate Ramp Rate.
			if not useRateVariable:
				# User entered a ramp rate value.
				if len(rampRate) > 0:
					try:
						rampRate = float(rampRate)
						if (rampRate < 0) or (rampRate > 540):
							isError = True
							errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
							errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
					except ValueError:
						isError = True
						errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
					except Exception as e:
						isError = True
						errorsDict['rate'] = "Invalid Ramp Rate value: {}  @line#:{}".format(e,sys.exc_info()[2].tb_lineno)
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
			else:
				# User specified that they'd select a variable as the ramp rate source.
				# Make sure they actually selected one.
				if rateVariable == "":
					isError = True
					errorsDict['rateVariable'] = "No variable was selected. Please select an Indigo variable as the ramp rate source."
					errorsDict['showAlertText'] += errorsDict['rateVariable'] + "\n\n"
				else:
					# Since a variable ID was given, convert it to an integer.
					rateVariable = int(rateVariable)

			# If there were no errors...
			if not isError:
				descString += "set hue device:\"{}\" color temperature to".format(device.name)
				if preset != "custom":
					descString += " preset color recipe \"{}\"".format(preset)
				else:
					if temperatureSource == "custom":
						descString += " custom value {}K".format(temperature)
					elif temperatureSource == "variable":
						descString += " value in variable \"{}\"".format(indigo.variables[temperatureVariable].name)

					if brightnessSource == "custom":
						descString += " at {} % brightness".format(brightness)
					elif brightnessSource == "variable":
						descString += " using brightness value in variable \"{}\"".format(indigo.variables[brightnessVariable].name)
					elif brightnessSource == "dimmer":
						descString += " using brightness of device \"{}\"".format(indigo.devices[brightnessDevice].name)

				if useRateVariable :
					descString += " using ramp rate in variable \"{}\"".format(indigo.variables[rateVariable].name)
				else:
					if len(valuesDict.get('rate', "")) > 0:
						descString += " with ramp rate {} sec".format(rampRate)

		### EFFECT ###
		elif typeId == "effect":
			# First make sure this is a Hue device and not an attribute controller.
			if theType == "hueAttributeController":
				isError = True
				errorsDict['device'] = "This action cannot be applied to Hue Device Attribute Controllers. Please cancel the configuration dialog and select a Hue device to control."
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"
			# If it is a valid device, check everything else.
			# Make sure this device can handle the color effect.
			elif not device.pluginProps.get('SupportsRGB', False):
				isError = True
				errorsDict['device'] = "The \"{}\" device does not support color effects. Choose a different device.".format(device.name)
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"

			# Make sure an effect was specified.
			effect = valuesDict.get('effect', "")
			if not effect:
				isError = True
				errorsDict['effect'] = "No effect setting was selected."
				errorsDict['showAlertText'] += errorsDict['effect'] + "\n\n"
			else:
				descString = "set hue device:\"{}\"  effect to \"{}\"".format(device.name, effect )

		### SAVE PRESET ###
		elif typeId == "savePreset":
			# First make sure this is a Hue device and not an attribute controller.
			if theType == "hueAttributeController":
				isError = True
				errorsDict['device'] = "This action cannot be applied to Hue Device Attribute Controllers. Please cancel the configuration dialog and select a Hue device to control."
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"
			# If it is a valid device, check everything else.
			elif device.deviceTypeId in kLightDeviceTypeIDs:
				htype = device.pluginProps.get('type', False)
				if htype not in kCompatibleDeviceIDType:
				#if modelId not in kCompatibleDeviceIDs:
					isError = True
					errorsDict['device'] = "The \"{}\" device is not a compatible Hue device. Please choose a different device.".format(device.name)
					errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"

			# Make sure the Preset Name isn't too long.
			if len(valuesDict.get('presetName', "")) > 50:
				isError = True
				errorsDict['presetName'] = "The Preset Name is too long. Please use a name that is no more than 50 characters long."
				errorsDict['showAlertText'] += errorsDict['presetName'] + "\n\n"

			# Make sure a Preset was selected.
			presetId = valuesDict.get('presetId', "")
			if presetId == "":
				isError = True
				errorsDict['presetId'] = "No Preset was selected."
				errorsDict['showAlertText'] += errorsDict['presetId'] + "\n\n"
			else:
				descString = "save hue device:\"{}\" settings to preset {}".format(device.name,presetId)

			# Validate Ramp Rate.
			rampRate = valuesDict.get('rate', "")
			if len(rampRate) > 0:
				try:
					rampRate = float(rampRate)
					if (rampRate < 0) or (rampRate > 540):
						isError = True
						errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
				except ValueError:
					isError = True
					errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
					errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
				except Exception as e:
					isError = True
					errorsDict['rate'] = "Invalid Ramp Rate value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
					errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"

		### RECALL PRESET ###
		elif typeId == "recallPreset":
			# First make sure this is a Hue device and not an attribute controller.
			if theType == "hueAttributeController":
				isError = True
				errorsDict['device'] = "This action cannot be applied to Hue Device Attribute Controllers. Please cancel the configuration dialog and select a Hue device to control."
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"
			# Make sure the model is a supported light model and the device is a light (as opposed to a sensor, etc).
			elif device.deviceTypeId not in kLightDeviceTypeIDs and device.deviceTypeId not in kGroupDeviceTypeIDs:
				isError = True
				errorsDict['device'] = "The \"{}\" wrong dev type. Please choose a Hue light or group device.".format(device.name)
				errorsDict['showAlertText'] += errorsDict['device'] + "\n\n"
				self.indiLOG.log(30,"recallPreset(1E)  valuesDict: {}\n  typeId: {}, name:{}; types accepted:{}; {}.".format(valuesDict, device.deviceTypeId, device.name, kLightDeviceTypeIDs, kGroupDeviceTypeIDs))

			# Make sure a Preset was selected.
			presetId = valuesDict.get('presetId', "")
			if presetId == "":
				isError = True
				errorsDict['presetId'] = "No Preset was selected."
				errorsDict['showAlertText'] += errorsDict['presetId'] + "\n\n"
			else:
				# Make sure the preset isn't empty.
				if len(self.pluginPrefs['presets'][int(presetId) - 1][1]) < 1:
					isError = True
					errorsDict['presetId'] = "This Preset is empty. Please choose a Preset with data already saved to it (one with an asterisk (*) next to the number)."
					errorsDict['showAlertText'] += errorsDict['presetId'] + "\n\n"
				else:
					descString = "recall hue device:\"{}\" settings from preset {}".format(device.name, presetId)

			# Validate Ramp Rate.
			rampRate = valuesDict.get('rate', "")
			if len(rampRate) > 0:
				try:
					rampRate = float(rampRate)
					if (rampRate < 0) or (rampRate > 540):
						isError = True
						errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
						errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
				except ValueError:
					isError = True
					errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
					errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"
				except Exception as e:
					isError = True
					errorsDict['rate'] = "Invalid Ramp Rate value: {}  @line#:{}".format(e,sys.exc_info()[2].tb_lineno)
					errorsDict['showAlertText'] += errorsDict['rate'] + "\n\n"

		### CATCH ALL ###
		else:
			isError = True
			errorsDict['presetId'] = "The typeId \"{}\" wasn't recognized.".format(typeId)
			errorsDict['showAlertText'] += errorsDict['presetId'] + "\n\n"

		# Define the description value.
		valuesDict['description'] = descString
		# Return an error if one exists.
		if isError:
			errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
			return (False, valuesDict, errorsDict)

		return (True, valuesDict)


	# HUB List Generator
	########################################
	def getalldevicesxlist(self, filter="", valuesDict=None, typeId="", targetId=0):
		"""
		Return a list of all Indigo plugin devices as (id, name) tuples for UI list generation.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    targetId (int, default 0): the target Indigo device ID for list callbacks

		Returns:
		    list: list of (deviceId, name) tuples for all Indigo plugin devices
		"""
		xList = list()
		self.bridgesAvailableSelected = ""
		for devId in self.deviceCopiesFromIndigo:
			dev = self.deviceCopiesFromIndigo[devId]
			xList.append((dev.id,dev.name))
		return xList


	# HUB List Generator
	########################################
	def gwListGenerator(self, filter="", valuesDict=None, typeId="", targetId=0):
		"""
		Generate a list of available and configured Hue bridges for UI hub selection dropdowns.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    targetId (int, default 0): the target Indigo device ID for list callbacks

		Returns:
		    list: list of (hubNumber, label) tuples for all configured Hue bridges
		"""
		# Used in actions and device configuration windows that need a list of sensor devices.
		if self.decideMyLog("Starting"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting gwListGeneratorPrefs:  bridgesAvailable:{}, filter:{},\n  valuesDict: {}\n  typeId: {}\n  targetId: {}".format( self.bridgesAvailable, filter, str(valuesDict)[0:30], typeId, targetId))

		xList = list()
		availableIPHubs= list()
		self.bridgesAvailableSelected = ""
		for bridgeId in self.bridgesAvailable:
			if not self.bridgesAvailable[bridgeId]['linked']:
				found = False
				for hubNumber in self.ipAddresses:
					if self.ipAddresses[hubNumber] == self.bridgesAvailable[bridgeId]['ipAddress']:
						found = True
				if not found:
					availableIPHubs.append([self.bridgesAvailable[bridgeId]['ipAddress'], bridgeId])
			else:
				found = False
				for hubNumber in self.ipAddresses:
					if self.ipAddresses[hubNumber] == self.bridgesAvailable[bridgeId]['ipAddress']:
						found = True
				if not found:
					availableIPHubs.append([self.bridgesAvailable[bridgeId]['ipAddress'], bridgeId])


		for hubNumber in khubNumbersAvailable:
			if hubNumber in self.ipAddresses and  hubNumber in self.allV1Data and "lights" in self.allV1Data[hubNumber]:
				if filter == "" or filter in['active', 'notEmpty']:
					xList.append((hubNumber, "{}-{} fully configured and used".format(hubNumber, self.ipAddresses[hubNumber])))
				if filter == "api2" and self.apiVersion[hubNumber] == "2":
					xList.append((hubNumber, "{}-{}".format(hubNumber, self.ipAddresses[hubNumber])))
			elif hubNumber in self.ipAddresses and  hubNumber in self.allV1Data:
				if filter == "":
					xList.append((hubNumber, "{}-{} configured, not contacted ".format(hubNumber, self.ipAddresses[hubNumber])))
			elif hubNumber in self.ipAddresses:
				if filter == "" or filter == "notEmpty":
					xList.append((hubNumber,  "{}-{} ip# set, not configured yet".format(hubNumber, self.ipAddresses[hubNumber])))
			elif len(availableIPHubs) > 0 and self.isvalidIP(availableIPHubs[0][0]):
					xList.append((hubNumber,  "{}  detected, IP#{}, id:{} ".format(hubNumber, availableIPHubs[0][0], availableIPHubs[0][1])) )
					self.bridgesAvailableSelected = availableIPHubs[0][1]
					del availableIPHubs[0]
			else:
				if filter == "":
					xList.append((hubNumber,  "{} empty, can be used manually".format(hubNumber)))

		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"gwListGenerator: bridgesAvailableSelected:{}, Return hubNumber list is {}".format(self.bridgesAvailableSelected, xList) )

		return xList


	# set default Preferences Configuration.
	########################################
	def getPrefsConfigUiValues(self):
		"""
		Populate the preferences configuration dialog with current plugin settings and bridge data.

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		valuesDict = indigo.Dict()
		(valuesDict, errorsDict) = super(Plugin, self).getPrefsConfigUiValues()
		deviceTags.uiValues(valuesDict)	# Indigo 2026.1 device tags: shows the config section if this Indigo has them
		try:
			if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,'Starting  getPrefsConfigUiValues(self):')
			valuesDict['hubNumber'] 				= "0"
			valuesDict['address'] 					= self.ipAddresses.get('0',"")
			valuesDict['labelHostId'] 				= self.hostIds.get('0',"")
			valuesDict['gwAction'] 					= "keep"
			valuesDict['refreshCallbackMethod'] 	= "refreshPrefs"
			valuesDict['changeGW'] 					= False
			valuesDict['showGwAdd'] 				= False
			valuesDict['showGwMod'] 				= False
			valuesDict['showApiMod'] 				= False
			valuesDict['showGwDel'] 				= False
			valuesDict['showGwDisable'] 			= False
			valuesDict['pairMsg'] 					= ""
			valuesDict['gwModNewIp'] 				= ""
			#valuesDict['maxPresetCount'] 			= self.pluginPrefs.get('maxPresetCount', "30")
			#valuesDict['timeScaleFactor'] 			= self.pluginPrefs.get('timeScaleFactor',"1.0")
			#valuesDict['debugInit'] 				= self.pluginPrefs.get('debugInit',False)
			#valuesDict['debugLoop'] 				= self.pluginPrefs.get('debugLoop',False)
			#valuesDict['debugEditSetup'] 			= self.pluginPrefs.get('debugEditSetup',False)
			#valuesDict['debugReadFromBridge'] 		= self.pluginPrefs.get('debugReadFromBridge',False)
			#valuesDict['debugSendCommandsToBridge']	= self.pluginPrefs.get('debugSendCommandsToBridge',False)
			#valuesDict['debugUpdateIndigoDevices']	= self.pluginPrefs.get('debugUpdateIndigoDevices',False)
			#valuesDict['debugSpecial']				= self.pluginPrefs.get('debugSpecial',False)
			#valuesDict['debugall']					= self.pluginPrefs.get('debugall',False)
		except Exception:
				self.indiLOG.log(30,"", exc_info=True)

		return (valuesDict, errorsDict)


	# set hubNumber etc after button press
	########################################
	def refreshPrefs(self, valuesDict):
		"""
		Update preferences dialog UI visibility flags based on the selected gateway action.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		errorsDict = indigo.Dict()

		try:
			if self.findHueBridgesAreBeingupdated == "updating":
				valuesDict['showbridgesUpdateText'] = "bridges candidates are being updated"
			elif time.time() - self.findHueBridgesNowForce < 20 and time.time() - self.timeWhenNewBridgeRunFinished < 15:
				valuesDict['showbridgesUpdateText'] = "bridges candidates update finished"
			elif time.time() - self.timeWhenNewBridgeRunFinished < 60:
				valuesDict['showbridgesUpdateText'] = "bridges candidates updated last:{}s ago".format(int(time.time()-self.timeWhenNewBridgeRunFinished))
			else:
				valuesDict['showbridgesUpdateText'] = "bridges candidates might need update"



			valuesDict['showGWAction']					= False
			valuesDict['showGwAdd']						= False
			valuesDict['showGwClick']					= False
			valuesDict['showGwClick']					= False
			valuesDict['showGwDisable']					= False
			valuesDict['showApiMod']					= False
			valuesDict['showGwModIP']					= False
			valuesDict['showGwDel']						= False
			valuesDict['gwModNewIp']					= ""

			if  valuesDict['changeGW']:
				valuesDict['showGWAction']					= True

				if valuesDict['gwAction'] == "modIP":
					valuesDict['showGwModIP']				= True

				elif valuesDict['gwAction'] == "add":
					valuesDict['showGwAdd']					= True
					valuesDict['showGwClickConfirm']		= True
					if time.time() - self.lastGWConfirmClick < 0:
						valuesDict['showGwClick']			= True
						valuesDict['showGwClickConfirm']	= False
					if self.pairedBridgeExec == "success":
						errorsDict['showAlertText'] = "gateway paired successfully, don't forget to <Save>"
						self.pairedBridgeExec = ""
						return valuesDict, errorsDict

				elif valuesDict['gwAction'] == "delete":
					valuesDict['showGwDel']					= True


				elif valuesDict['gwAction'] == "disable":
					valuesDict['showGwDisable']				= True


		except Exception:
				self.indiLOG.log(30,"", exc_info=True)
		return valuesDict


	########################################
	# ignore device
	########################################
	def ignoreDeviceConfirm(self, valuesDict, item=None):
		"""
		Add a Hue device to the ignore list and save to disk so it will not be auto-created.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    item (str, default None): optional callback item argument

		Returns:
		    indigo.Dict: updated valuesDict
		"""

		indigoId = int(valuesDict['indigoId'])
		if indigoId not in indigo.devices:
			self.indiLOG.log(30,f"device to be ignored:{indigoId} does not exist")
			return valuesDict

		# get hue dev INFO
		dev = indigo.devices[indigoId]
		props = dev.pluginProps
		hubNumber = dev.states.get('bridge','0')
		if props.get('sensorId',None) is not None: 		ignoreHueDev = hubNumber+"/sensor/"+props['sensorId']
		elif props.get('bulbId',None) is not None: 		ignoreHueDev = hubNumber+"/light/"+props['bulbId']
		elif props.get('groupId',None) is not None: 	ignoreHueDev = hubNumber+"/group/"+props['groupId']
		elif dev.states.get('ownerId','') != '': 		ignoreHueDev = hubNumber+"/ownerId/"+dev.states.get('ownerId','')
		else: return valuesDict

		self.indiLOG.log(30,f"device to be ignored:{dev.name}  hue device info: {ignoreHueDev} (hub#/type/id#). It will still be updated until the indigo device is deleted, but will not be created")

		if "_hubnumber/devtype/id#" not in self.ignoreDevices:
			self.ignoreDevices['_hubnumber/devtype/id#'] = 0

		self.ignoreDevices[ignoreHueDev] = indigoId

		with open(self.indigoPreferencesPluginDir+"ignoreDevices.json","w") as f:
			f.write(json.dumps(self.ignoreDevices, indent=2))



		return valuesDict

	# unignoreDeviceConfirm
	########################################
	def unignoreDeviceConfirm(self, valuesDict, item=None):
		"""
		Remove a device from the ignored devices list and save to disk.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    item (str, default None): optional callback item argument

		Returns:
		    indigo.Dict: updated valuesDict
		"""

		hueId = valuesDict['ignoreHubTypeNumber']
		if hueId not in self.ignoreDevices:
			self.indiLOG.log(30,f"device to be un- ignored:{hueId} does not exist")
			return valuesDict
		self.indiLOG.log(30,f"device {hueId} (hub#/type/id#) will be accepted from now on again")
		del self.ignoreDevices[hueId]

		with open(self.indigoPreferencesPluginDir+"ignoreDevices.json","w") as f:
			f.write(json.dumps(self.ignoreDevices, indent=2))

		self.checkIfnewDevices()

		return valuesDict

	# getallIgnoredDevicesxlist
	########################################
	def getallIgnoredDevicesxlist(self, filter="", valuesDict=None, typeId="", targetId=0):
		"""
		Return a list of all currently ignored Hue device IDs for UI display.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    targetId (int, default 0): the target Indigo device ID for list callbacks

		Returns:
		    list: list of (hueDeviceKey, hueDeviceKey) tuples for ignored devices
		"""
		xList = list()
		for dev in self.ignoreDevices:
			xList.append((dev,dev))
		return xList




	# ignore device END
	########################################
	########################################

	# delete existing gateway
	########################################
	def confirmGWDel(self, valuesDict):
		"""
		Delete a bridge's configuration (IP, host ID, data) from the plugin and update preferences.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""

		isError = False
		errorsDict = indigo.Dict()
		errorsDict['showAlertText'] = ""
		try:
			#self.indiLOG.log(10,"confirmGWMod valuesDict:{}".format(valuesDict))
			self.pairedBridgeExec = ""
			if valuesDict['delGWList'] not in khubNumbersAvailable:
				errorsDict['showAlertText'] = "bridge# not selected"
				return valuesDict, errorsDict

			self.hubNumberSelected = valuesDict['delGWList']

			if self.hubNumberSelected in self.ipAddresses:
				for bridgeId in self.bridgesAvailable:
					if self.ipAddresses[self.hubNumberSelected] == self.bridgesAvailable[bridgeId]['ipAddress']:
						self.bridgesAvailable[bridgeId]['linked'] = False
				del self.ipAddresses[self.hubNumberSelected]

			if self.hubNumberSelected in self.allV1Data:
				del self.allV1Data[self.hubNumberSelected]

			if self.hubNumberSelected in self.apiVersion:
				self.apiVersion[self.hubNumberSelected] = "1"

			if self.hubNumberSelected in self.hostIds:
				self.hostIds[self.hubNumberSelected] = ""

			if self.hubNumberSelected in self.paired:
				del self.paired[self.hubNumberSelected]


			if self.hubNumberSelected in self.ipAddresses:
				del self.ipAddresses[self.hubNumberSelected]
			
			if self.hubNumberSelected in self.paired:
				self.paired[self.hubNumberSelected] = False
			

			if self.hubNumberSelected != "0":
				self.hubNumberSelected = "0"

			self.printHueData({"whatToPrint":"NoHudevice", "sortBy":""},"")
			errorsDict['showAlertText'] = "bridge deleted from indigo. Dont forget to <Save> at exit"
			valuesDict['gwAction'] = "keep"

			return valuesDict, errorsDict
		except Exception:
				self.indiLOG.log(30,"", exc_info=True)
		valuesDict['gwDelResponse'] = "check logfile"
		errorsDict['showAlertText'] = "check logfile for error message"
		return valuesDict, errorsDict

	# confirmDisable
	########################################
	def confirmDisable(self, valuesDict):
		"""
		Enable or disable a specific Hue bridge and start or stop its event listener accordingly.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""

		isError = False
		errorsDict = indigo.Dict()
		errorsDict['showAlertText'] = ""
		try:
			#self.indiLOG.log(10,"confirmGWMod valuesDict:{}".format(valuesDict))
			if valuesDict['modDisList'] not in khubNumbersAvailable:
				errorsDict['showAlertText'] = "bridge# not selected"
				return valuesDict, errorsDict

			hubNumber = valuesDict['modDisList']

			if not hubNumber in self.ipAddresses:
				errorsDict['showAlertText'] = "bridge does not have ip number"
				valuesDict['gwAction'] = "keep"
				return valuesDict, errorsDict

			test = valuesDict['enableDisable'] == "1"

			if self.hubIsEnabled[hubNumber] != test:
				self.hubIsEnabled[hubNumber] = test
				self.pluginPrefs['hubIsEnabled'] = json.dumps(self.hubIsEnabled)
				if test:
					self.updateAllHueListsForce()
					self.checkIfListenerIsRunning(onlyThisOne=hubNumber)
					
				else:
					if hubNumber in self.listenThread:
						self.listenThread[hubNumber]['status'] = "stop"
			
			errorsDict['showAlertText'] = "bridge is enabled:{}  <Save> at exit".format(self.hubIsEnabled[hubNumber])
			valuesDict['gwAction'] = "disable"

			return valuesDict, errorsDict
		except Exception:
				self.indiLOG.log(30,"", exc_info=True)
		errorsDict['showAlertText'] = "check logfile for error message"
		return valuesDict, errorsDict




	# modify existing gateway
	########################################
	def confirmGWIP(self, valuesDict):
		"""
		Update the IP address for an existing bridge after validating the new IP.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		try:
			errorsDict = indigo.Dict()
			errorsDict['showAlertText'] = ""
			self.indiLOG.log(10,"confirmGWMod valuesDict:{}".format(valuesDict))
			if valuesDict['modGWList'] not in khubNumbersAvailable:
				errorsDict['showAlertText'] = "bridge# not selected"
				return valuesDict, errorsDict


			self.hubNumberSelected = valuesDict['modGWList']
			newIpNumber = valuesDict['gwModNewIp']

			if not self.isvalidIP(newIpNumber):
				valuesDict['gwModNewIp'] = "not a valid Ip address"
				self.indiLOG.log(10,"confirmGWMod not a valid Ip address")
				errorsDict['showAlertText'] = "Not a valid IP# entered"
				return valuesDict, errorsDict

			if self.hubNumberSelected in self.ipAddresses:
				self.ipAddresses[self.hubNumberSelected] = newIpNumber
				errorsDict['showAlertText'] = "IP# changed successfully, dont forget to <Save> at exit"
				valuesDict['gwAction'] = "keep"
				return valuesDict, errorsDict

			else:
				errorsDict['showAlertText'] = "first define bridge"
				return valuesDict, errorsDict



			return valuesDict
		except Exception:
				self.indiLOG.log(30,"", exc_info=True)

		errorsDict['showAlertText'] = "check logfile for error message"
		return valuesDict, errorsDict


	# set hubNumber etc after button press
	########################################
	def selHubNumberGWPair(self, valuesDict):
		"""
		Set the selected bridge number and load or auto-detect its IP address and host ID for pairing.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		try:
			errorsDict = indigo.Dict()
			errorsDict['showAlertText'] = ""
			valuesDict['hostId'] = ""

			self.hubNumberSelected = valuesDict['hubNumber']
			if self.decideMyLog("Special") or self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"selHubNumberGWPair: (1) hubNumberSelected :{}, Values passed:\n{}".format(self.hubNumberSelected , str(valuesDict)[0:50]))

			if self.hubNumberSelected  not in khubNumbersAvailable:
				if self.decideMyLog("Special") or self.decideMyLog("Init"): self.indiLOG.log(10,"selHubNumberGWPair bad hubNumber given {}".format(self.hubNumberSelected ))
				valuesDict['showAlertText'] = "Bridge# wrong"
				return valuesDict, errorsDict

			self.tryAutoCreatePairTimeWindow = 0
			self.tryAutoCreatePairValuesDict = dict()
			## option keep / create
			if self.decideMyLog("EditSetup"): self.indiLOG.log(10,"selHubNumberGWPair: bridgesAvailableSelected:{}, hubVersions:{}".format(self.bridgesAvailableSelected,  self.hubVersion))

			if self.bridgesAvailableSelected == "":
				if self.hubNumberSelected in self.ipAddresses:
					valuesDict['address'] = self.ipAddresses[self.hubNumberSelected]
					self.selHubNumberLast = time.time() + 180
					if self.hubNumberSelected in self.hostIds:
						valuesDict['hostId'] = self.hostIds[self.hubNumberSelected]
				else:
					valuesDict['address'] = ""
					valuesDict['showAlertText'] = "Enter IP # Manually"
					self.selHubNumberLast = time.time() + 180
			else:
					bridgeId = self.bridgesAvailableSelected
					self.indiLOG.log(20,"selHubNumberGWPair: (3) bridgeId:{}, ip:{}".format(bridgeId,  self.bridgesAvailable[bridgeId]['ipAddress']))
					if self.isvalidIP(self.bridgesAvailable[bridgeId]['ipAddress']):
						valuesDict['address'] = self.bridgesAvailable[bridgeId]['ipAddress']
						self.ipAddresses[self.hubNumberSelected] = valuesDict['address']
						self.selHubNumberLast = time.time() + 120
						if self.hubNumberSelected in self.hostIds:
							valuesDict['hostId'] = self.hostIds[self.hubNumberSelected]
						self.tryAutoCreatePairTimeWindow = time.time() + self.tryAutoCRepeat 
						self.tryAutoCreatePairValuesDict = copy.copy(valuesDict)
						self.tryAutoCreatePairValuesDict['autoSearch'] = True
					else:
						valuesDict['address'] = ""
						valuesDict['showAlertText'] = "Enter IP # Manually"
						self.selHubNumberLast = time.time() + 180

					self.findHueBridgesNow = time.time() + 10
			self.lastGWConfirmClick  = time.time() + 180
			self.indiLOG.log(20,"selHubNumberGWPair: (4) hubNumberSelected:{}, ipAddress:{}, hostId:{},".format(self.hubNumberSelected, self.ipAddresses.get(self.hubNumberSelected,"none"), valuesDict['hostId'] ))


			# bridge type (old/pro -> api v1/v2) is auto-detected in restartPairing; no manual pick here
			if self.hubNumberSelected not in self.ipAddresses:
				self.indiLOG.log(20,"error hubnumer:{} not in ip address lists:{}".format(self.hubNumberSelected,   self.ipAddresses))
				valuesDict['showAlertText'] = "ip # not set"
				return valuesDict, errorsDict



		except Exception:
				self.indiLOG.log(30,"", exc_info=True)
		return valuesDict

	########################################
	# Hue bridge Pairing Methods
	########################################

	# Start/Restart Pairing with Hue bridge
	########################################
	def testIfRestartPairing(self):
		"""
		Check if an auto-pair time window is active and call restartPairing if due.

		Returns:
		    None
		"""
		if time.time() - self.tryAutoCreatePairTimeWindow >= 0:
			# auto-pair window has expired — stop retrying
			self.tryAutoCreatePairValuesDict = dict()
			self.tryAutoCreatePairTimeWindow = 0
			return
		if time.time() - self.lastTimeFor['autoCreate']  < self.deltaRefresh['autoCreate']: return

		if self.tryAutoCreatePairValuesDict != dict():
			self.lastTimeFor['autoCreate'] = time.time()
			self.restartPairing(self.tryAutoCreatePairValuesDict)
		else:
			self.tryAutoCreatePairTimeWindow = 0


	# Start/Restart Pairing with Hue bridge
	########################################
	def restartPairing(self, valuesDict):
		"""
		Connect to a Hue bridge at the given IP, verify it is a Hue bridge, and register a new API user.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		# This method should only be used as a callback method from the
		#   plugin configuration dialog's "Pair Now" button.
		if self.decideMyLog("Starting") or self.decideMyLog("Init"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting restartPairing.")
		isError = False
		errorsDict = indigo.Dict()
		errorsDict['showAlertText'] = ""
		self.pairedBridgeExec = "starting"

		if "autoSearch" in valuesDict and valuesDict['autoSearch'] == True:
			autoSearch = True
		else:
			autoSearch = False
			self.tryAutoCreatePairTimeWindow = 0
			self.tryAutoCreatePairValuesDict = dict()

		if not self.isvalidIP(valuesDict['address']):
			self.indiLOG.log(20,"starting restartPairing. not a valid ip address \"{}\".".format(valuesDict['address']))
			errorsDict['showAlertText'] = "ip number is wrong"
			return valuesDict, errorsDict

		if (self.hubNumberSelected not in khubNumbersAvailable)  or ((time.time() - self.selHubNumberLast) > 0):
			self.indiLOG.log(20,"Starting restartPairing. Bridge not confirmed #{}, type:{}, (cond:{}? ) available bridge slots:{}, time window:{} >0?".format(self.hubNumberSelected, type(self.hubNumberSelected), self.hubNumberSelected  not in khubNumbersAvailable,  khubNumbersAvailable, time.time() - self.selHubNumberLast))
			if not autoSearch: errorsDict['showAlertText'] = "\"Select Bridge\" not confirmed (or last select is expired), click on CONFIRM (again) to select the bridge # you like to add , see log for details"
			return valuesDict, errorsDict

		# If there haven't been any errors so far, try to connect to the Hue bridge to see
		#   if it's actually a Hue bridge.
		try:
			if self.decideMyLog("Init"): self.indiLOG.log(10,"Verifying that a Hue bridge exists at IP address \"{}\".".format(valuesDict['address']))
			# Auto-detect the bridge type instead of asking the user: a working https/clip-v2 endpoint => Pro
			# (api v2), otherwise an http-only old bridge (api v1). None => not reachable right now.
			detectedVer = self._detectBridgeApi(valuesDict['address'])
			if detectedVer is None:
				self.doErrorLog("Bridge at {} did not respond (ping/connect failed); cannot pair.".format(valuesDict['address']))
				if not autoSearch: errorsDict['showAlertText'] = "bridge not reachable (ping/connect failed)"
				return valuesDict, errorsDict
			self.hubVersion[self.hubNumberSelected] = detectedVer
			self.apiVersion[self.hubNumberSelected] = detectedVer
			self.indiLOG.log(20,"Auto-detected bridge {} as {} (api v{})".format(self.hubNumberSelected, "pro" if detectedVer=="2" else "old", detectedVer))
			https = self.httpS[detectedVer]


			command = https+"://{}/api/nouser/config".format(valuesDict['address'])
			if self.decideMyLog("Special") or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Accessing URL: {}".format(command))
			self.setBridgeBusy(self.hubNumberSelected, command, calledFrom="restartPairing")
			r = requests.get(command, timeout=kTimeout, headers={'Connection':'close'}, verify=False)
			self.resetBridgeBusy(self.hubNumberSelected, command, len(r.content))
			if self.decideMyLog("Special"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Got response:\n{}".format(r.content))

			# Quick and dirty check to see if this is a Philips Hue bridge.
			try:
				makeJ =(r.content).decode("utf-8")
				makeJ = json.loads(makeJ)
				self.resetBridgeBusy(self.hubNumberSelected, "", 0)
			except Exception:
				self.indiLOG.log(40,"", exc_info=True)
				try:
					makeJ = json.loads(r.content)
					self.resetBridgeBusy(self.hubNumberSelected, "", 0)
				except:
					makeJ = dict()
			if "modelid" not in makeJ:
				# If "Philips hue bridge" doesn't exist in the response, it's not a Hue bridge.
				self.indiLOG.log(20,"No \"modelId\":  string found in response. This isn't a Hue bridge. (initial test /nouser/config ):\n{}".format(r.content))
				if not autoSearch: errorsDict['showAlertText'] = "hue response string not found, not Hue Bridge"
				return valuesDict, errorsDict
			else:
				# This is likely a Hue bridge.
				self.indiLOG.log(20,"Verified that this is a Hue bridge. name:{}, modelId:{}".format(makeJ.get("name",""), makeJ['modelid']))

		except requests.exceptions.Timeout:
			self.resetBridgeBusy(self.hubNumberSelected, "", 0)
			self.doErrorLog("Connection to {} timed out after {} seconds.".format(valuesDict['address'], kTimeout))
			if not autoSearch: errorsDict['showAlertText'] = "timeout connecting to bridge"
			return valuesDict, errorsDict

		except requests.exceptions.ConnectionError:
			self.resetBridgeBusy(self.hubNumberSelected, "", 0)
			self.doErrorLog("Connection to {} failed. There was a connection error.".format(valuesDict['address']))
			isError = True
			if not autoSearch: errorsDict['showAlertText'] = "error connecting to bridge"
			return valuesDict, errorsDict

		except Exception:
			self.resetBridgeBusy(self.hubNumberSelected, "", 0)
			self.indiLOG.log(40,"", exc_info=True)
			if not autoSearch: errorsDict['showAlertText'] = "general error  connecting to bridge"
			return valuesDict, errorsDict

		# There weren't any errors, so...
		# Request a username/key.
		try:

			self.indiLOG.log(20,"Attempting to pair with the Hue bridge at \"{}\".".format(valuesDict['address']))

			# Always request a client key; old bridges simply ignore the extra field and return just a username.
			requestData = json.dumps({"devicetype":"Indigo Hue Lights#1", "generateclientkey":True})

			command = https+"://{}/api".format(valuesDict['address'])
			if self.decideMyLog("SendCommandsToBridge") or self.decideMyLog("Special"): self.indiLOG.log(10,"SEND {}, data={}".format(command, requestData) )
			self.setBridgeBusy(self.hubNumberSelected, command, calledFrom="restartPairing-2")
			r = requests.post(command, data=requestData, timeout=kTimeout, headers={'Connection':'close'}, verify=False)
			self.resetBridgeBusy(self.hubNumberSelected, command, len(r.content))
			responseData = json.loads(r.content)
			if self.decideMyLog("Special") or self.decideMyLog("ReadFromBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Got response {}".format(responseData))

			# We should have a single response item
			if len(responseData) == 1:
				# Get the first item
				firstResponseItem = responseData[0]

				# See if we got an error.
				errorDict = firstResponseItem.get('error', None)
				if errorDict is not None:
					# We got an error.
					errorCode = errorDict.get('type', None)

					if errorCode == 101:
						# Center link button wasn't pressed on bridge yet.
						errorText = self.doErrorLog("Unable to pair with the Hue bridge. Press the center button on the Hue bridge, then click the \"Pair Now\" button.", level=30)
						isError = True
						errorsDict['startPairingButton'] = errorText
						if not autoSearch: errorsDict['showAlertText'] += errorsDict['startPairingButton'] + "\n\n"
						return valuesDict, errorsDict

					elif errorCode == 4:
						errorText = self.doErrorLog("Error #4 likely wrong bridge type selected: {}  should be 2 = pro ".format( self.hubVersion[self.hubNumberSelected]), level=30)
						errorsDict['showAlertText'] += errorText
						return valuesDict, errorsDict

					else:
						errorText = self.doErrorLog("Error #{} from the Hue bridge. Description: \"{}\".".format(errorCode, errorDict.get('description', "(No Description)")), level=30)
						errorsDict['showAlertText'] += errorText
						return valuesDict, errorsDict

				# See if we got a success response.
				successDict = firstResponseItem.get('success', None)
				if successDict is not None:
					# Pairing was successful.
					self.indiLOG.log(20,"Paired with Hue bridge successfully.")
					# The plugin was paired with the Hue bridge.
					self.paired[self.hubNumberSelected] = True
					# Get the username provided by the bridge.
					hueUsername = successDict.get('username','empty')
					clientkey = successDict.get('clientkey','empty')
					if self.decideMyLog("Init"): self.indiLOG.log(10,"Username / clientkey assigned by Hue bridge to Hue Lights plugin: {} / {}".format(hueUsername, clientkey))
					if len(hueUsername) < 10:
						errorText = self.doErrorLog("Unable to pair with the Hue bridge. Bad username response: {}".format(successDict), level=30)
						errorsDict['showAlertText'] += errorText
						return valuesDict, errorsDict

					# Set the plugin's hostId to the new username.
					self.hostIds[self.hubNumberSelected] = hueUsername
					# Make sure the new username is returned to the config dialog.
					valuesDict['hostId'] = hueUsername
					valuesDict['hostIds'] = json.dumps(self.hostIds)
					self.pluginPrefs['hostIds'] = valuesDict['hostIds']
					self.pluginPrefs['hostId'] = valuesDict['hostId']
					self.ipAddresses[self.hubNumberSelected ] = valuesDict['address']
					self.indiLOG.log(20,"validatePrefsConfigUi: Verified that this is a Hue bridge. Dont forget to <Save> at exit")
					errorsDict['showAlertText'] = "parring done successfully. Dont forget to <Save> at exit"
					valuesDict['addresses'] = json.dumps(self.ipAddresses)
					valuesDict['gwAction'] = "keep"
					self.pluginPrefs['addresses'] = valuesDict['addresses']
					self.lastGWConfirmClick  = 0
					self.tryAutoCreatePairTimeWindow = 0
					self.tryAutoCreatePairValuesDict = dict()
					self.pairedBridgeExec = "success"
					self.lastTimeHTTPGet[self.hubNumberSelected]['all'] = time.time() - 1000
					return valuesDict, errorsDict
			else:
				# The Hue bridge is acting weird.  There should have been only 1 response.
				errorText = self.doErrorLog("Invalid response from Hue bridge. Check the IP address and try again.")
				if self.decideMyLog("ReadFromBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Response from Hue bridge contained {} items.".format(len(responseData)))
				if not autoSearch: errorsDict['showAlertText'] += errorText
				return valuesDict, errorsDict

		except requests.exceptions.Timeout:
			self.resetBridgeBusy(self.hubNumberSelected, "", 0)
			self.indiLOG.log(40,"Connection to {}  failed,timed out after {} seconds.".format(valuesDict['address'], kTimeout), exc_info=True)
			errorText = "Unable to reach the bridge. Please check the IP address and ensure that the Indigo server and Hue bridge are connected to the network."
			if not autoSearch: errorsDict['showAlertText'] += errorText
			return valuesDict, errorsDict

		except requests.exceptions.ConnectionError:
			self.resetBridgeBusy(self.hubNumberSelected, "", 0)
			self.indiLOG.log(40,"Connection to ip#:{} There was a connection error".format( valuesDict['address']), exc_info=True)
			errorsDict['startPairingButton'] = "Connection error. Please check the IP address and ensure that the Indigo server and Hue bridge are connected to the network."
			if not autoSearch: errorsDict['showAlertText'] += errorsDict['startPairingButton'] + "\n\n"
			return valuesDict, errorsDict

		except Exception:
			self.resetBridgeBusy(self.hubNumberSelected, "", 0)
			self.indiLOG.log(40,"Connection to  ip#:{}  failed".format(valuesDict['address']), exc_info=True)
			errorsDict['startPairingButton'] = "Connection error. Please check the IP address and ensure that the Indigo server and Hue bridge are connected to the network."
			if not autoSearch: errorsDict['showAlertText'] += errorsDict['startPairingButton'] + "\n\n"
			return valuesDict, errorsDict


		self.resetBridgeBusy(self.hubNumberSelected, "", 0)
		return valuesDict, errorsDict


	# Validate Preferences Configuration.
	########################################
	def validatePrefsConfigUi(self, valuesDict):
		"""
		Validate the preferences configuration dialog, checking maxPresetCount range and debug levels.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (bool success, indigo.Dict valuesDict) or (False, valuesDict, errorsDict) on error
		"""
		statsSqlIgnore.prefsChanged(valuesDict)	# default for the statistics states in the SQL logger changed: all devices
		deviceTags.prefsChanged(valuesDict)	# Indigo 2026.1 device tags: tags on / off or the color changed: all devices of the plugin
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"validatePrefsConfigUi: Values passed:\n{}".format(valuesDict))
		isError = False
		errorsDict = indigo.Dict()
		errorsDict['showAlertText'] = ""

		maxPresetCount = valuesDict.get('maxPresetCount', "")
		self.readEventTimerPrefs(valuesDict)
		self.applyGeneralPrefs(valuesDict)

		self.getDebugLevels(valuesDict)

		if maxPresetCount == "":
			# The field was left blank.
			if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"validatePrefsConfigUi: maxPresetCount was left blank. Setting value to 30.")
			maxPresetCount = "30"
			valuesDict['maxPresetCount'] = maxPresetCount
		else:
			# Make sure this is a valid number.
			try:
				maxPresetCount = int(maxPresetCount)
				if maxPresetCount < 1 or maxPresetCount > 100:
					isError = True
					errorsDict['maxPresetCount'] = "Preset Memories must be a number between 1 and 100."
					errorsDict['showAlertText'] += errorsDict['maxPresetCount'] + "\n\n"
			except ValueError:
				isError = True
				errorsDict['maxPresetCount'] = "The Preset Memories must be a number between 1 and 100."
				errorsDict['showAlertText'] += errorsDict['maxPresetCount'] + "\n\n"
			except Exception as e:
				isError = True
				errorsDict['maxPresetCount'] = "The Preset Memories must be a number between 1 and 100. Error: {}  @line#:{}".format(e,sys.exc_info()[2].tb_lineno)
				errorsDict['showAlertText'] += errorsDict['maxPresetCount'] + "\n\n"


		# Return an error if one exists.
		if isError:
			errorsDict['showAlertText'] = errorsDict['showAlertText'].strip()
			self.findHueBridgesNow = time.time()  +10
			return (False, valuesDict, errorsDict)
		else:
			self.findHueBridgesNow = time.time()  +10
			for hubNumber in self.ipAddresses:
				self.lastTimeHTTPGet[hubNumber]['all'] = time.time() + 10

			return (True, valuesDict)


	# Plugin Configuration Dialog Closed
	########################################
	def closedPrefsConfigUi(self, valuesDict, userCancelled):
		"""
		Save plugin preferences when the configuration dialog is closed without cancellation.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    userCancelled (bool): True if the user cancelled the dialog

		Returns:
		    None
		"""
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"closedPrefsConfigUi: Starting closedPrefsConfigUi.")

		# If the user didn't cancel the changes, take any needed actions as a result of the changes made.
		if not userCancelled:
			# Configuration was saved.

			self.readEventTimerPrefs(valuesDict)
			self.applyGeneralPrefs(valuesDict)
			valuesDict['sendDeviceUpdatesTo']   = "{}".format(self.sendDeviceUpdatesTo)	# persist the cleaned value

			self.logAnyChanges					= valuesDict.get('logAnyChanges', kDefaultPluginPrefs['logAnyChanges'])
			# NOTE: a changed NumberOfSecondsEventRestart is picked up by checkIfListenerIsRunning (main
			# loop), which restarts the listener with a fresh session within ~10s — no reload needed.

			# self.rgbIndigoMax is set at startup from the Indigo version (100. or 255.) and has no
			# prefs-dialog field — do not touch it here (a stale 'rgbmax' block used to corrupt it to 1.0/2.55)

			self.pluginPrefs['addresses'] 		= json.dumps(self.ipAddresses)
			self.pluginPrefs['hostIds'] 		= json.dumps(self.hostIds)
			self.pluginPrefs['hubVersion'] 		= json.dumps(self.hubVersion)
			self.pluginPrefs['apiVersion'] 		= json.dumps(self.apiVersion)
			self.pluginPrefs['hubIsEnabled'] 		= json.dumps(self.hubIsEnabled)

			# If the number of Preset Memories was changed, add or remove Presets as needed.
			self.maxPresetCount = int(valuesDict.get('maxPresetCount', "30"))
			presets = self.pluginPrefs.get('presets', "")
			presetCount = len(presets)
			if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"closedPrefsConfigUi: pluginPrefs contains {} presets.".format(presetCount))
			# If there are fewer Presets in the prefs than the maxPresetCount, add the reset.
			if presetCount < self.maxPresetCount:
				self.indiLOG.log(20,"Preset Memories number increased to {}.".format(self.maxPresetCount))
				if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"closedPrefsConfigUi: ... Adding {} presets to bring total to {}.".format(self.maxPresetCount - presetCount, self.maxPresetCount))
				for aNumber in range(presetCount + 1,self.maxPresetCount + 1):
					# Add ever how many presets are needed to make a total of the maximum presets allowed.
					# Create a blank sub-list for storing preset name and preset states.
					preset = list()
					# Add the preset name.
					preset.append('Preset {}'.format(aNumber))
					# Add the empty preset states Indigo dictionary
					preset.append(indigo.Dict())
					# Add the sub-list to the empty presets list.
					presets.append(preset)
				# Replace the list of Presets in the prefs with the new list.
				self.pluginPrefs['presets'] = presets
				self.indiLOG.log(20,"... {} Presets added.  There are now {} Presets.".format(self.maxPresetCount - presetCount, self.maxPresetCount))
			# If there are more presets than are allowed by maxPresetCount, remove the extra Presets.
			elif presetCount > self.maxPresetCount:
				if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"closedPrefsConfigUi: ... Deleting the last {} Presets to bring the total to {}.".format(presetCount - self.maxPresetCount, self.maxPresetCount) )
				self.indiLOG.log(30,"WARNING:  You've decreased the number of Preset Memories, so we're deleting the last {} Presets to bring the total to {}.  This cannot be undone.".format(presetCount - self.maxPresetCount, self.maxPresetCount) )
				for aNumber in range(presetCount - 1,self.maxPresetCount - 1,-1):
					# Remove every Preset after the maxPresetCount limit, starting from the last Preset and moving backward up the list of Presets.
					# If this Preset has data in it, log it in the Indigo log before deleting it.
					preset = presets[aNumber]
					presetName = preset[0]
					presetData = preset[1]
					if len(presetData) > 0:
						# Preset has data in it.
						try:
							# Prior to version 1.2.4, this key did not exist in the presets.
							presetRate = self.pluginPrefs['presets'][aNumber][2]
							# Round the saved preset ramp rate to the nearest 10th.
							presetRate = round(presetRate, 1)
						except Exception:
							# Key probably doesn't exist. Proceed as if no rate was saved.
							presetRate = -1
							pass

						# Display the Preset data in the Indigo log.
						logRampRate = "{} sec".format(presetRate)
						if presetRate == -1:
							logRampRate = "(none specified)"
						self.indiLOG.log(20,"... Preset {} ({}) has data. The following data will be deleted:\nRamp Rate: {}\n{}".format(aNumber + 1, presetName, logRampRate, presetData))
					# Now delete the Preset.
					del presets[aNumber]
					self.indiLOG.log(20,"... Preset {} deleted.".format(aNumber + 1) )

				# Replace the list of Presets in the prefs with the new list.
				self.pluginPrefs['presets'] = presets
				if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"closedPrefsConfigUi: pluginPrefs now contains {} Presets.".format(self.maxPresetCount) )
		else:
			self.indiLOG.log(30,"Configuration changes not saved! ie any bridge add/del/mod not saved")
		return


	# Did Device Communications Properties Change?
	########################################
	#
	# Overriding default method to reduce the number of times a device
	#   automatically recreated by Indigo.
	#
	########################################
	def didDeviceCommPropertyChange(self, origDev, newDev):
		"""
		Return True only if the relevant Hue device ID property changed, minimizing unnecessary device reloads.

		Args:
		    origDev (indigo.device): the original device before property changes
		    newDev (indigo.device): the new device after property changes

		Returns:
		    bool: True if successful or condition met, False otherwise
		"""
		# Automatically called by plugin host when device properties change.
		# We only want to reload the device if the Hue device associated with it has chnaged.
		# For Hue bulbs and lights...
		if origDev.deviceTypeId in kLightDeviceTypeIDs:
			if origDev.pluginProps['bulbId'] != newDev.pluginProps['bulbId']:
				return True
			return False
		# For Hue groups...
		elif origDev.deviceTypeId in kGroupDeviceTypeIDs:
			if origDev.pluginProps['groupId'] != newDev.pluginProps['groupId']:
				return True
			return False
		# For sensors...
		## changed KW
		elif origDev.deviceTypeId in kMotionSensorTypeIDs+kTemperatureSensorTypeIDs+kLightSensorTypeIDs+kSwitchTypeIDs:
			try:
				if origDev.pluginProps['sensorId'] != newDev.pluginProps['sensorId']:
					return True
			except: return False
			return False
		else:
			# This is some device type other than a supported device type, so do the
			#   default action of returning True if anything has changed.
			if origDev.pluginProps != newDev.pluginProps:
				return True
			return False


	# Get Device State List
	########################################
	#
	# Overriding default method to get a dynamically generated device state list
	#    based on the device properties (namely, for lighting type devices, if
	#    it supports color and/or color temperature).
	#
	########################################
	def getDeviceStateList(self, device):
		"""
		Return a dynamically filtered device state list based on device color and dimming capabilities.

		Args:
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    indigo.List: the list of device state definitions for the given device
		"""
		# This method is automatically called by the plugin host every time the Indigo server needs
		#    to know anything about the device, so when a trigger or control page is shown and whenever
		#    a list of device states needs to be populated in some UI menu or to trigger an action.
		#if self.decideMyLog("Edit"): self.indiLOG.log(10,"Starting getDeviceStateList for the \"{}\" device".format(device.name) )
		# Get the default state list (based on the Devices.xml file in the plugin).
		stateList = indigo.PluginBase.getDeviceStateList(self, device)
		# Only proceed to modify the state list if it isn't empty.
		if stateList is not None:
			# Modify the state list based on device type.
			# -- LightStrips --
			if device.deviceTypeId == "hueLightStrips" and device.configured:
				# Iterate through the default state list and remove states that aren't appropriate
				#    for this specific device's capabilities (based on device properties).
				if self.decideMyLog("Loop"): self.indiLOG.log(10,"Modifying default hueLightStrips Indigo device states to reflect actual states supported by this specific Hue device.")
				item = -10
				while True:
					for item in range (0, len (stateList)):
						stateDict = stateList[item]
						# Remove all color attributes if the device doesn't support any color.
						if not device.pluginProps.get('SupportsColor', False):
							if stateDict['Key'] in ['colorMode', 'colorMode.ui', 'colorTemp', 'colorTemp.ui', 'whiteLevel', 'whiteLevel.ui', 'whiteTemperature', 'whiteTemperature.ui', 'colorRed', 'colorRed.ui', 'colorGreen', 'colorGreen.ui', 'colorBlue', 'colorBlue.ui', 'colorX', 'colorX.ui', 'colorY', 'colorY.ui', 'hue', 'hue.ui', 'saturation', 'saturation.ui', 'redLevel', 'redLevel.ui', 'greenLevel', 'greenLevel.ui', 'blueLevel', 'blueLevel.ui']:
								if self.decideMyLog("Loop"): self.indiLOG.log(10,"\"{}\" does not support any color. Removing the \"{}\" state from the device.".format(device.name, stateDict['Key']) )
								del stateList[item]
								# Break out of the for loop to restart it with the new length of the stateList.
								break

						# Remove RGB color related states.
						if not device.pluginProps.get('SupportsRGB', False):
							if stateDict['Key'] in ['colorRed', 'colorRed.ui', 'colorGreen', 'colorGreen.ui', 'colorBlue', 'colorBlue.ui', 'colorX', 'colorX.ui', 'colorY', 'colorY.ui', 'hue', 'hue.ui', 'saturation', 'saturation.ui', 'redLevel', 'redLevel.ui', 'greenLevel', 'greenLevel.ui', 'blueLevel', 'blueLevel.ui']:
								if self.decideMyLog("Loop"): self.indiLOG.log(10,"\"{}\" does not support RGB color. Removing the \"{}\" state from the device.".format(device.name, stateDict['Key']) )
								del stateList[item]
								# Break out of the for loop to restart it with the new length of the stateList.
								break

						# Remove color temperature related states.
						if not device.pluginProps.get('SupportsWhiteTemperature', False):
							if stateDict['Key'] in ['colorTemp', 'colorTemp.ui', 'whiteLevel', 'whiteLevel.ui', 'whiteTemperature', 'whiteTemperature.ui']:
								if self.decideMyLog("Loop"): self.indiLOG.log(10,"\"{}\" does not support color temperature. Removing the \"{}\" state from the device.".format(device.name, stateDict['Key']) )
								del stateList[item]
								# Break out of the for loop to restart it with the new length of the stateList.
								break

					# If the for loop wasn't broken before all the items were tested, then all states
					#    that should be removed have been and we can break out of the while loop.
					if item == len (stateList) - 1:
						break

			# The below commented out lines are an example of how to add states if needed.
			## if SomeOtherDeviceCondition:
				## someNumState = self.getDeviceStateDictForNumberType("someNumState", "Some Level Label", "Some Level Label")
				## someStringState = self.getDeviceStateDictForStringType("someStringState", "Some Level Label", "Some Level Label")
				## someOnOffBoolState = self.getDeviceStateDictForBoolOnOffType("someOnOffBoolState", "Some Level Label", "Some Level Label")
				## someYesNoBoolState = self.getDeviceStateDictForBoolYesNoType("someYesNoBoolState", "Some Level Label", "Some Level Label")
				## someOneZeroBoolState = self.getDeviceStateDictForBoolOneZeroType("someOneZeroBoolState", "Some Level Label", "Some Level Label")
				## someTrueFalseBoolState = self.getDeviceStateDictForBoolTrueFalseType("someTrueFalseBoolState", "Some Level Label", "Some Level Label")
				## stateList.append(someNumState)
				## stateList.append(someStringState)
				## stateList.append(someOnOffBoolState)
				## stateList.append(someYesNoBoolState)
				## stateList.append(someOneZeroBoolState)
				## stateList.append(someTrueFalseBoolState)

			# per-state daily min/max/average and change/trend states, each group behind its own
			# checkbox in device config (opt-in, default off - nothing changes for existing devices)
			if device.deviceTypeId in K_MINMAX_TRACKED:
				props = device.pluginProps
				for st in K_MINMAX_TRACKED[device.deviceTypeId]:
					groups = list()
					if props.get("minMaxEnable_"+st, False):  groups.append(K_MINMAX_SUFFIXES)
					if props.get("enableChanges_"+st, False): groups.append(K_CHANGES_SUFFIXES)
					for group in groups:
						for suf, code in group:
							if   code == "n": stateList.append(self.getDeviceStateDictForNumberType(st+suf, st+suf, st+suf))
							elif code == "i": stateList.append(self.getDeviceStateDictForIntegerType(st+suf, st+suf, st+suf))
							else:             stateList.append(self.getDeviceStateDictForStringType(st+suf, st+suf, st+suf))

		# Return the updated state list.
		return stateList


	########################################
	# Indigo Control Methods
	########################################

	# Dimmer/Relay Control Actions
	########################################
	def actionControlDimmerRelay(self, action, device):
		"""
		Dispatch dimmer/relay actions (on/off/toggle/brightness/brighten-by/dim-by) to the appropriate Hue command methods.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		try:
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting actionControlDimmerRelay for device {}. action: {}".format(device.name, action))
		except Exception:
				self.indiLOG.log(30,"Starting actionControlDimmerRelay for device {}. (Unable to display action or device data".format(device.name), exc_info=True)
		# Get the current brightness (if it's not an on/off only device) and on/off state of the device.
		if device.deviceTypeId != "hueOnOffDevice":
			currentBrightness = device.states['brightnessLevel']

		currentOnState = device.states['onOffState']
		# Get key variables
		command = action.deviceAction

		logChanges =  (self.pluginPrefs['logAnyChanges'] == "yes")   or   self.trackSpecificDevice == device.id   or   (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
		if self.trackSpecificDevice == device.id:	sendLog = 20
		else: 										sendLog = self.sendDeviceUpdatesTo
		#self.indiLOG.log(20,"action: {}".format(command))

		theId, theType = self.getDeviceIdAndType(device)
		if theId is None: return  

		# Act based on the type of device.
		#
		# -- Hue Bulbs --
		#
		if theType== "hueBulb":
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"Command is {}, Bulb is {}".format(command, theId))

			##### TURN ON #####
			if command == indigo.kDeviceAction.TurnOn:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device on:\n{}".format(action))
				except Exception:
					self.indiLOG.log(30,"device on: Unable to display action data", exc_info=True)
				# Turn it on.
				self.doOnOff(device, True)

			##### TURN OFF #####
			elif command == indigo.kDeviceAction.TurnOff:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device off:\n{}".format(action))
				except Exception:
					self.indiLOG.log(30,"device off: Unable to display action data", exc_info=True)
				# Turn it off by setting the brightness to minimum.
				self.doOnOff(device, False)

			##### TOGGLE #####
			elif command == indigo.kDeviceAction.Toggle:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device toggle:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device toggle: Unable to display action data", exc_info=True)
				if currentOnState :
					# It's on. Turn it off.
					self.doOnOff(device, False)
				else:
					# It's off. Turn it on.
					self.doOnOff(device, True)

			##### SET BRIGHTNESS #####
			elif command == indigo.kDeviceAction.SetBrightness:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device set brightness:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device set brightness: Unable to display action data", exc_info=True)
				brightnessLevel = int(round(action.actionValue * 255.0 / 100.0))
				# Set the new brightness level on the bulb.
				self.doBrightness(device, brightnessLevel)

			##### BRIGHTEN BY #####
			elif command == indigo.kDeviceAction.BrightenBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device increase brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device increase brightness by: Unable to display action data", exc_info=True)
				brightnessLevel = currentBrightness + action.actionValue
				if brightnessLevel > 100:
					brightnessLevel = 100
				# Set the new brightness level on the bulb.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### DIM BY #####
			elif command == indigo.kDeviceAction.DimBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device decrease brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device decrease brightness: Unable to display action data", exc_info=True)
				brightnessLevel = currentBrightness - action.actionValue
				if brightnessLevel < 0:
					brightnessLevel = 0
				# Set the new brightness level on the bulb.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### SET COLOR LEVELS #####
			elif command == indigo.kDimmerRelayAction.SetColorLevels:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action))
				except Exception:
					self.indiLOG.log(30,"device request status: Unable to display action data", exc_info=True)

				actionColorVals = action.actionValue

				# Construct a list of channel keys that are possible for what this device
				# supports. It may not support RGB or may not support white levels, for
				# example, depending on how the device's properties (SupportsColor, SupportsRGB,
				# SupportsWhite, SupportsTwoWhiteLevels, SupportsWhiteTemperature) have
				# been specified.
				channelKeys= list()
				if device.supportsRGB:
					channelKeys.extend(['redLevel', 'greenLevel', 'blueLevel'])
				if device.supportsWhiteTemperature:
					channelKeys.extend(['whiteTemperature', 'whiteLevel'])
				redLevel = 0
				greenLevel = 0
				blueLevel = 0
				whiteLevel = 0
				colorTemp = 0

				# Enumerate through the possible color channels and extract each
				# value from the actionValue (actionColorVals).
				for channel in channelKeys:
					if channel in actionColorVals:
						channelValue = float(actionColorVals[channel])
						channelValueByte = int(round(channelValue / self.rgbIndigoMax * self.rgbmaxAPi1))  # make sure it is 0-255

						if channel in device.states:
							if channel == "redLevel":
								redLevel = channelValueByte
							elif channel == "greenLevel":
								greenLevel = channelValueByte
							elif channel == "blueLevel":
								blueLevel = channelValueByte
							elif channel == "whiteLevel":
								whiteLevel = channelValueByte
							elif channel == "whiteTemperature":
								# The Indigo 7 interface allows users to select color temperature
								#   values over 6500 and (with Indigo 7.0) below 2000. Correct
								#   out of range values here.
								# The "brightness" variable contains the color temperature value in this case.
								if channelValue > 6500.0:
									channelValue = 6500.0
								if channelValue < 2000.0:
									channelValue = 2000.0
								colorTemp = channelValue
				if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: Detected color change values of redLevel: {}, greenLevel: {}, blueLevel: {}, whiteLevel: {}, whiteTemperature: {}.".format(redLevel, greenLevel, blueLevel, whiteLevel, colorTemp))
				# The "Set RGBW Levels" action in Indigo 7.0 can have Red, Green, Blue and White levels, as well as
				#   White Temperature for devices that support both RGB and White levels (even if the device doesn't
				#   support simultaneous RGB and W settings).  We have to, therefor, make assumptions based on which
				#   keys are passed and what values are in those keys.
				#
				# Start with whiteTemperature.  If it was the only key passed, the user is making changes to the
				#   light via the Indigo UI.
				if actionColorVals.get('whiteTemperature', None) is not None:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: whiteTemperature is not empty.")
					if actionColorVals.get('whiteLevel', None) is None and actionColorVals.get('redLevel', None) is None and actionColorVals.get('greenLevel', None) is None and actionColorVals.get('blueLevel', None) is None:
						if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: red, green, blue and white levels are all empty")
						# Since the whiteLevel was not sent, use the existing brightness as the whiteLevel.
						self.doColorTemperature(device, colorTemp, int(round(currentBrightness * 255.0 / 100.0)))
					# If both whiteTemperature and whiteLevel keys were sent at the same time, the Indigo Set RGBW
					#    Levels action is being used, in which case, we still want to use the color temperature method,
					#    but use the whiteLevel as the brightness instead of the current brightness if it's over zero.
					elif actionColorVals.get('whiteLevel', None) is not None and float(actionColorVals.get('whiteLevel')) > 0:
						if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: whiteLevel is not empty and is greater than zero")
						self.doColorTemperature(device, colorTemp, whiteLevel)
					# Otherwise, use RGB to set the color of the light.
					else:
						if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: using RGB to change device color.")
						self.doRGB(device, redLevel, greenLevel, blueLevel)
				# Now see if we're only being sent whiteLevel.  If so, the White level slider in the Indigo UI is being
				#   used.  Treat the white level like an inverse saturation slider (100 = zero saturation).
				elif actionColorVals.get('whiteLevel', None) is not None and actionColorVals.get('redLevel', None) is None and actionColorVals.get('greenLevel', None) is None and actionColorVals.get('blueLevel', None) is None:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: whiteLevel is not empty, but red, green and blue levels are.")
					newSaturation = 255 - whiteLevel
					if newSaturation < 0:
						newSaturation = 0
					self.doHSB(device, min(65535, int(round(device.states['hue'] * 182.04))), newSaturation, int(round(currentBrightness * 255.0 / 100.0)))	# hue state is 0-360 degrees; doHSB expects 0-65535
				# If we're not changing color temperature or saturation (white level), use RGB.
				else:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: using RGB to change device color.")
					self.doRGB(device, redLevel, greenLevel, blueLevel)

			##### REQUEST STATUS #####
			elif command == indigo.kDeviceAction.RequestStatus:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device request status: Unable to display action data ", exc_info=True)
				# Log the new brightness.
				self.indiLOG.log(20,"Sent Hue Lights  \"{}\" status request (received: {})".format( device.name, device.states['brightnessLevel']))

			#### CATCH ALL #####
			else:
				self.indiLOG.log(20,"Unhandled command \"{}\"".format(command))
		#
		# -- Hue Ambiance --
		#
		if theType == "hueAmbiance":
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"Command is {}, Bulb is {}".format(command, theId))

			##### TURN ON #####
			if command == indigo.kDeviceAction.TurnOn:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device on:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device on: Unable to display action data", exc_info=True)
				# Turn it on.
				self.doOnOff(device, True)

			##### TURN OFF #####
			elif command == indigo.kDeviceAction.TurnOff:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device off:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device off: Unable to display action data", exc_info=True)
				# Turn it off by setting the brightness to minimum.
				self.doOnOff(device, False)

			##### TOGGLE #####
			elif command == indigo.kDeviceAction.Toggle:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device toggle:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device toggle: Unable to display action data", exc_info=True)
				if currentOnState :
					# It's on. Turn it off.
					self.doOnOff(device, False)
				else:
					# It's off. Turn it on.
					self.doOnOff(device, True)

			##### SET BRIGHTNESS #####
			elif command == indigo.kDeviceAction.SetBrightness:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device set brightness:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device set brightness: Unable to display action data", exc_info=True)
				brightnessLevel = int(round(action.actionValue * 255.0 / 100.0))
				# Save the new brightness level into the device properties.
				# Set the new brightness level on the bulb.
				self.doBrightness(device, brightnessLevel)

			##### BRIGHTEN BY #####
			elif command == indigo.kDeviceAction.BrightenBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device increase brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device increase brightness by: Unable to display action data", exc_info=True)
				brightnessLevel = currentBrightness + action.actionValue
				if brightnessLevel > 100:
					brightnessLevel = 100
				# Save the new brightness level into the device properties.
				# Set the new brightness level on the bulb.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### DIM BY #####
			elif command == indigo.kDeviceAction.DimBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device decrease brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device decrease brightness by: Unable to display action data", exc_info=True)
				brightnessLevel = currentBrightness - action.actionValue
				if brightnessLevel < 0:
					brightnessLevel = 0
				# Save the new brightness level into the device properties.
				# Set the new brightness level on the bulb.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### SET COLOR LEVELS #####
			elif command == indigo.kDimmerRelayAction.SetColorLevels:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device request status: Unable to display action data", exc_info=True)

				actionColorVals = action.actionValue

				# Construct a list of channel keys that are possible for what this device
				# supports. It may not support RGB or may not support white levels, for
				# example, depending on how the device's properties (SupportsColor, SupportsRGB,
				# SupportsWhite, SupportsTwoWhiteLevels, SupportsWhiteTemperature) have
				# been specified.
				channelKeys= list()
				if device.supportsRGB:
					channelKeys.extend(['redLevel', 'greenLevel', 'blueLevel'])
				if device.supportsWhiteTemperature:
					channelKeys.extend(['whiteTemperature', 'whiteLevel'])
				redLevel = 0
				greenLevel = 0
				blueLevel = 0
				whiteLevel = 0
				colorTemp = 0

				# Enumerate through the possible color channels and extract each
				# value from the actionValue (actionColorVals).
				for channel in channelKeys:
					if channel in actionColorVals:
						channelValue = float(actionColorVals[channel])
						channelValueByte = int(round(channelValue / self.rgbIndigoMax * self.rgbmaxAPi1))

						if channel in device.states:
							if channel == "redLevel":
								redLevel = channelValueByte
							elif channel == "greenLevel":
								greenLevel = channelValueByte
							elif channel == "blueLevel":
								blueLevel = channelValueByte
							elif channel == "whiteLevel":
								whiteLevel = channelValueByte
							elif channel == "whiteTemperature":
								# The Indigo 7 interface allows users to select color temperature
								#   values over 6500 and (with Indigo 7.0) below 2000. Correct
								#   out of range values here.
								# The "brightness" variable contains the color temperature value in this case.
								if channelValue > 6500.0:
									channelValue = 6500.0
								if channelValue < 2000.0:
									channelValue = 2000.0
								colorTemp = channelValue
				if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"actionControlDimmerRelay: Detected color change values of redLevel: {}, greenLevel: {}, blueLevel: {}, whiteLevel: {}, whiteTemperature: {}.".format(redLevel, greenLevel, blueLevel, whiteLevel, colorTemp))
				# The "Set RGBW Levels" action in Indigo 7.0 can have Red, Green, Blue and White levels, as well as
				#   White Temperature for devices that support both RGB and White levels (even if the device doesn't
				#   support simultaneous RGB and W settings).  We have to, therefor, make assumptions based on which
				#   keys are passed and what values are in those keys.
				#
				# Start with whiteTemperature.  If it was the only key passed, the user is making changes to the
				#   light via the Indigo UI.
				if actionColorVals.get('whiteTemperature', None) is not None:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: whiteTemperature is not empty.")
					if actionColorVals.get('whiteLevel', None) is None:
						if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: white level is empty")
						# Since the whiteLevel was not sent, use the existing brightness as the whiteLevel.
						self.doColorTemperature(device, colorTemp, int(round(currentBrightness * 255.0 / 100.0)))
					# If both whiteTemperature and whiteLevel keys were sent at the same time, it must be a Python
					#    script call, in which case, we still want to use the color temperature method, but use
					#    the whiteLevel as the brightness instead of the current brightness if it's over zero.
					else:
						if float(actionColorVals.get('whiteLevel', 0)) > 0:
							if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: whiteLevel is not empty and is greater than zero.")
							self.doColorTemperature(device, colorTemp, whiteLevel)
						else:
							# A whiteLevel of 0 (or lower) is the same as a brightness of 0. Turn off the light.
							if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: whiteLevel is not empty but is equal to zero.")
							self.doOnOff(device, False)
				# Now see if we're only being sent whiteLevel.  If so, the White level slider in the Indigo UI is being
				#   used.  Treat the white level like the brightness level for ambiance lights.
				elif actionColorVals.get('whiteLevel', None) is not None:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: whiteTemperature is empty but whiteLevel is not empty.")
					# Set the new brightness level on the bulb.
					self.doBrightness(device, int(round(actionColorVals.get('whiteLevel', 0) * 255.0 / 100.0)))

			##### REQUEST STATUS #####
			elif command == indigo.kDeviceAction.RequestStatus:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device request status: Unable to display action data", exc_info=True)
				# Log the new brightness.
				if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" status request (received: {})".format( device.name, device.states['brightnessLevel']))

			#### CATCH ALL #####
			else:
				self.indiLOG.log(20,"Unhandled command \"{}\"".format(command))

		#
		# -- Light Strips --
		#
		elif theType == "hueLightStrips":
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"Command is {}, Light Strip device is {}".format(command, theId))

			##### TURN ON #####
			if command == indigo.kDeviceAction.TurnOn:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device on:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device on: Unable to display action data", exc_info=True)
				# Turn it on.
				self.doOnOff(device, True)

			##### TURN OFF #####
			elif command == indigo.kDeviceAction.TurnOff:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device off:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device off: Unable to display action data", exc_info=True)
				# Turn it off by setting theSendCommandsToBridgebrightness to minimum.
				self.doOnOff(device, False)

			##### TOGGLE #####
			elif command == indigo.kDeviceAction.Toggle:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device toggle:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device toggle: Unable to display action data", exc_info=True)
				if currentOnState :
					# It's on. Turn it off.
					self.doOnOff(device, False)
				else:
					# It's off. Turn it on.
					self.doOnOff(device, True)

			##### SET BRIGHTNESS #####
			elif command == indigo.kDeviceAction.SetBrightness:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device set brightness:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device set brightness: Unable to display action data", exc_info=True)
				brightnessLevel = int(round(action.actionValue * 255.0 / 100.0))
				# Set the new brightness level on the bulb.
				self.doBrightness(device, brightnessLevel)

			##### BRIGHTEN BY #####
			elif command == indigo.kDeviceAction.BrightenBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device increase brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device increase brightness by: Unable to display action data", exc_info=True)
				brightnessLevel = currentBrightness + action.actionValue
				if brightnessLevel > 100:
					brightnessLevel = 100
				# Set the new brightness level on the bulb.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### DIM BY #####
			elif command == indigo.kDeviceAction.DimBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device decrease brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device decrease brightness by: Unable to display action data", exc_info=True)
				brightnessLevel = currentBrightness - action.actionValue
				if brightnessLevel < 0:
					brightnessLevel = 0
				# Save the new brightness level into the device properties.
				# Set the new brightness level on the device.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### SET COLOR LEVELS #####
			elif command == indigo.kDimmerRelayAction.SetColorLevels:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device request status: Unable to display action data", exc_info=True)

				actionColorVals = action.actionValue

				# Construct a list of channel keys that are possible for what this device
				# supports. It may not support RGB or may not support white levels, for
				# example, depending on how the device's properties (SupportsColor, SupportsRGB,
				# SupportsWhite, SupportsTwoWhiteLevels, SupportsWhiteTemperature) have
				# been specified.
				channelKeys= list()
				if device.supportsRGB:
					channelKeys.extend(['redLevel', 'greenLevel', 'blueLevel'])
				if device.supportsWhiteTemperature:
					channelKeys.extend(['whiteTemperature', 'whiteLevel'])
				redLevel = 0
				greenLevel = 0
				blueLevel = 0
				whiteLevel = 0
				colorTemp = 0

				# Enumerate through the possible color channels and extract each
				# value from the actionValue (actionColorVals).
				for channel in channelKeys:
					if channel in actionColorVals:
						channelValue = float(actionColorVals[channel])
						channelValueByte = int(round(channelValue / self.rgbIndigoMax * self.rgbmaxAPi1))

						if channel in device.states:
							if channel == "redLevel":
								redLevel = channelValueByte
							elif channel == "greenLevel":
								greenLevel = channelValueByte
							elif channel == "blueLevel":
								blueLevel = channelValueByte
							elif channel == "whiteLevel":
								whiteLevel = channelValueByte
							elif channel == "whiteTemperature":
								# The Indigo 7 interface allows users to select color temperature
								#   values over 6500 and (with Indigo 7.0) below 2000. Correct
								#   out of range values here.
								# The "brightness" variable contains the color temperature value in this case.
								if channelValue > 6500.0:
									channelValue = 6500.0
								if channelValue < 2000.0:
									channelValue = 2000.0
								colorTemp = channelValue
				if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: Detected color change values of redLevel: {}, greenLevel: {}, blueLevel: {}, whiteLevel: {}, whiteTemperature: {}.".format(redLevel, greenLevel, blueLevel, whiteLevel, colorTemp))
				# The "Set RGBW Levels" action in Indigo 7.0 can have Red, Green, Blue and White levels, as well as
				#   White Temperature for devices that support both RGB and White levels (even if the device doesn't
				#   support simultaneous RGB and W settings).  We have to, therefor, make assumptions based on which
				#   keys are passed and what values are in those keys.
				#
				# Start with whiteTemperature.  If it was the only key passed, the user is making changes to the
				#   light via the Indigo UI.
				if actionColorVals.get('whiteTemperature', None) is not None:
					self.indiLOG.log(20,"actionControlDimmerRelay: whiteTemperature is not empty.")
					if actionColorVals.get('whiteLevel', None) is None and actionColorVals.get('redLevel', None) is None and actionColorVals.get('greenLevel', None) is None and actionColorVals.get('blueLevel', None) is None:
						self.indiLOG.log(20,"actionControlDimmerRelay: red, green, blue and white levels are all empty")
						# Since the whiteLevel was not sent, use the existing brightness as the whiteLevel.
						if device.supportsWhiteTemperature:
							self.doColorTemperature(device, colorTemp, int(round(currentBrightness * 255.0 / 100.0)))
						else:
							self.doErrorLog("The \"{}\" device does not support color temperature. The requested change was not applied.".format(device.name))
					# If both whiteTemperature and whiteLevel keys were sent at the same time, the Indigo Set RGBW
					#    Levels action is being used, in which case, we still want to use the color temperature method,
					#    but use the whiteLevel as the brightness instead of the current brightness if it's over zero.
					elif actionColorVals.get('whiteLevel', None) is not None and float(actionColorVals.get('whiteLevel')) > 0:
						self.indiLOG.log(20,"actionControlDimmerRelay: whiteLevel is not empty and is greater than zero")
						if device.supportsWhiteTemperature:
							self.doColorTemperature(device, colorTemp, whiteLevel)
						else:
							self.doErrorLog("The \"{}\" device does not support color temperature. The requested change was not applied.".format(device.name))
					# Otherwise, use RGB to set the color of the light.
					else:
						if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: using RGB to change device color.")
						self.doRGB(device, redLevel, greenLevel, blueLevel)
				# Now see if we're only being sent whiteLevel.  If so, the White level slider in the Indigo UI is being
				#   used.  Treat the white level like an inverse saturation slider (100 = zero saturation).
				elif actionColorVals.get('whiteLevel', None) is not None and actionColorVals.get('redLevel', None) is None and actionColorVals.get('greenLevel', None) is None and actionColorVals.get('blueLevel', None) is None:
					self.indiLOG.log(20,"actionControlDimmerRelay: whiteLevel is not empty, but red, green and blue levels are.")
					newSaturation = 255 - whiteLevel
					if newSaturation < 0:
						newSaturation = 0
					self.doHSB(device, min(65535, int(round(device.states['hue'] * 182.04))), newSaturation, int(round(currentBrightness * 255.0 / 100.0)))	# hue state is 0-360 degrees; doHSB expects 0-65535
				# If we're not changing color temperature or saturation (white level), use RGB.
				else:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: using RGB to change device color.")
					self.doRGB(device, redLevel, greenLevel, blueLevel)

			##### REQUEST STATUS #####
			elif command == indigo.kDeviceAction.RequestStatus:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device request status: Unable to display action data", exc_info=True)
				# Log the new brightness.
				if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" status request (received: {})".format( device.name, device.states['brightnessLevel']))

			#### CATCH ALL #####
			else:
				self.indiLOG.log(20,"Unhandled command \"{}\"" .format(command))

		#
		# -- LivingColors Bloom --
		#
		elif theType== "hueLivingColorsBloom":
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"Command is {}, LivingColors Bloom device is {}".format(command, theId))

			##### TURN ON #####
			if command == indigo.kDeviceAction.TurnOn:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device on:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device on: Unable to display action data", exc_info=True)
				# Turn it on.
				self.doOnOff(device, True)

			##### TURN OFF #####
			elif command == indigo.kDeviceAction.TurnOff:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device off:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device off: Unable to display action data", exc_info=True)
				# Turn it off by setting the brightness to minimum.
				self.doOnOff(device, False)

			##### TOGGLE #####
			elif command == indigo.kDeviceAction.Toggle:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device toggle:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device toggle: Unable to display action data", exc_info=True)
				if currentOnState :
					# It's on. Turn it off.
					self.doOnOff(device, False)
				else:
					# It's off. Turn it on.
					self.doOnOff(device, True)

			##### SET BRIGHTNESS #####
			elif command == indigo.kDeviceAction.SetBrightness:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device set brightness:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device set brightness: Unable to display action data", exc_info=True)
				brightnessLevel = int(round(action.actionValue * 255.0 / 100.0))
				# Set the new brightness level on the bulb.
				self.doBrightness(device, brightnessLevel)

			##### BRIGHTEN BY #####
			elif command == indigo.kDeviceAction.BrightenBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device increase brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device increase brightness by: Unable to display action data", exc_info=True)
				brightnessLevel = currentBrightness + action.actionValue
				if brightnessLevel > 100:
					brightnessLevel = 100
				# Set the new brightness level on the bulb.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### DIM BY #####
			elif command == indigo.kDeviceAction.DimBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device decrease brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device decrease brightness by: Unable to display action data", exc_info=True)
				brightnessLevel = currentBrightness - action.actionValue
				if brightnessLevel < 0:
					brightnessLevel = 0
				# Set the new brightness level on the device.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### SET COLOR LEVELS #####
			elif command == indigo.kDimmerRelayAction.SetColorLevels:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device request status: Unable to display action data", exc_info=True)

				actionColorVals = action.actionValue

				# Construct a list of channel keys that are possible for what this device
				# supports. It may not support RGB or may not support white levels, for
				# example, depending on how the device's properties (SupportsColor, SupportsRGB,
				# SupportsWhite, SupportsTwoWhiteLevels, SupportsWhiteTemperature) have
				# been specified.
				channelKeys= list()
				if device.supportsRGB:
					channelKeys.extend(['redLevel', 'greenLevel', 'blueLevel'])
				if device.supportsWhiteTemperature:
					channelKeys.extend(['whiteTemperature', 'whiteLevel'])
				redLevel = 0
				greenLevel = 0
				blueLevel = 0
				whiteLevel = 0
				colorTemp = 0

				# Enumerate through the possible color channels and extract each
				# value from the actionValue (actionColorVals).
				for channel in channelKeys:
					if channel in actionColorVals:
						channelValue = float(actionColorVals[channel])
						channelValueByte = int(round(channelValue / self.rgbIndigoMax * self.rgbmaxAPi1))

						if channel in device.states:
							if channel == "redLevel":
								redLevel = channelValueByte
							elif channel == "greenLevel":
								greenLevel = channelValueByte
							elif channel == "blueLevel":
								blueLevel = channelValueByte
							elif channel == "whiteLevel":
								whiteLevel = channelValueByte
							elif channel == "whiteTemperature":
								# The Indigo 7 interface allows users to select color temperature
								#   values over 6500 and (with Indigo 7.0) below 2000. Correct
								#   out of range values here.
								# The "brightness" variable contains the color temperature value in this case.
								if channelValue > 6500.0:
									channelValue = 6500.0
								if channelValue < 2000.0:
									channelValue = 2000.0
								colorTemp = channelValue
				if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: Detected color change values of redLevel: {}, greenLevel: {}, blueLevel: {}, whiteLevel: {}, whiteTemperature: {}.".format(redLevel, greenLevel, blueLevel, whiteLevel, colorTemp))
				# The "Set RGBW Levels" action in Indigo 7.0 can have Red, Green, Blue and White levels, as well as
				#   White Temperature for devices that support both RGB and White levels (even if the device doesn't
				#   support simultaneous RGB and W settings).  We have to, therefor, make assumptions based on which
				#   keys are passed and what values are in those keys.
				#
				# Start with whiteTemperature.  If it was the only key passed, the user is making changes to the
				#   light via the Indigo UI.
				if actionColorVals.get('whiteTemperature', None) is not None:
					self.indiLOG.log(20,"actionControlDimmerRelay: whiteTemperature is not empty.")
					if actionColorVals.get('whiteLevel', None) is None and actionColorVals.get('redLevel', None) is None and actionColorVals.get('greenLevel', None) is None and actionColorVals.get('blueLevel', None) is None:
						self.indiLOG.log(20,"actionControlDimmerRelay: red, green, blue and white levels are all empty")
						# Since the whiteLevel was not sent, use the existing brightness as the whiteLevel.
						if device.supportsWhiteTemperature:
							self.doColorTemperature(device, colorTemp, int(round(currentBrightness * 255.0 / 100.0)))
						else:
							self.doErrorLog("The \"{}\" device does not support color temperature. The requested change was not applied.".format(device.name))
					# If both whiteTemperature and whiteLevel keys were sent at the same time, the Indigo Set RGBW
					#    Levels action is being used, in which case, we still want to use the color temperature method,
					#    but use the whiteLevel as the brightness instead of the current brightness if it's over zero.
					elif actionColorVals.get('whiteLevel', None) is not None and float(actionColorVals.get('whiteLevel')) > 0:
						self.indiLOG.log(20,"actionControlDimmerRelay: whiteLevel is not empty and is greater than zero")
						if device.supportsWhiteTemperature:
							self.doColorTemperature(device, colorTemp, whiteLevel)
						else:
							self.doErrorLog("The \"{}\" device does not support color temperature. The requested change was not applied".format(device.name))
					# Otherwise, use RGB to set the color of the light.
					else:
						if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: using RGB to change device color.")
						self.doRGB(device, redLevel, greenLevel, blueLevel)
				# Now see if we're only being sent whiteLevel.  If so, the White level slider in the Indigo UI is being
				#   used.  Treat the white level like an inverse saturation slider (100 = zero saturation).
				elif actionColorVals.get('whiteLevel', None) is not None and actionColorVals.get('redLevel', None) is None and actionColorVals.get('greenLevel', None) is None and actionColorVals.get('blueLevel', None) is None:
					self.indiLOG.log(20,"actionControlDimmerRelay: whiteLevel is not empty, but red, green and blue levels are.")
					newSaturation = 255 - whiteLevel
					if newSaturation < 0:
						newSaturation = 0
					self.doHSB(device, min(65535, int(round(device.states['hue'] * 182.04))), newSaturation, int(round(currentBrightness * 255.0 / 100.0)))	# hue state is 0-360 degrees; doHSB expects 0-65535
				# If we're not changing color temperature or saturation (white level), use RGB.
				else:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"actionControlDimmerRelay: using RGB to change device color.")
					self.doRGB(device, redLevel, greenLevel, blueLevel)

			##### REQUEST STATUS #####
			elif command == indigo.kDeviceAction.RequestStatus:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device request status: Unable to display action data", exc_info=True)
				# Log the new brightness.
				if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" status request (received: {})".format( device.name, device.states['brightnessLevel']))

			#### CATCH ALL #####
			else:
				self.indiLOG.log(20,"Unhandled command \"{}\"" .format(command))
			pass

		#
		# -- LivingWhites --
		#
		elif theType == "hueLivingWhites":
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"Command is {}, LivingWhites device is {}".format(command, theId))

			##### TURN ON #####
			if command == indigo.kDeviceAction.TurnOn:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device on:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device on: Unable to display action data", exc_info=True)
				# Turn it on.
				self.doOnOff(device, True)

			##### TURN OFF #####
			elif command == indigo.kDeviceAction.TurnOff:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device off:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device off: Unable to display action data", exc_info=True)
				# Turn it off by setting the brightness to minimum.
				self.doOnOff(device, False)

			##### TOGGLE #####
			elif command == indigo.kDeviceAction.Toggle:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device toggle:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device toggle: Unable to display action data", exc_info=True)
				if currentOnState :
					# It's on. Turn it off.
					self.doOnOff(device, False)
				else:
					# It's off. Turn it on.
					self.doOnOff(device, True)

			##### SET BRIGHTNESS #####
			elif command == indigo.kDeviceAction.SetBrightness:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device set brightness:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device set brightness: Unable to display action data", exc_info=True)
				brightnessLevel = int(round(action.actionValue * 255.0 / 100.0))
				# Set the new brightness level on the bulb.
				self.doBrightness(device, brightnessLevel)

			##### BRIGHTEN BY #####
			elif command == indigo.kDeviceAction.BrightenBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device increase brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device increase brightness by: Unable to display action data", exc_info=True)
				brightnessLevel = currentBrightness + action.actionValue
				if brightnessLevel > 100:
					brightnessLevel = 100
				# Set the new brightness level on the bulb.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### DIM BY #####
			elif command == indigo.kDeviceAction.DimBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device decrease brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device decrease brightness by: Unable to display action data", exc_info=True)
				brightnessLevel = currentBrightness - action.actionValue
				if brightnessLevel < 0:
					brightnessLevel = 0
				# Set the new brightness level on the device.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### SET COLOR LEVELS #####
			elif command == indigo.kDimmerRelayAction.SetColorLevels:
				# This command should never be sent to this type of device because
				#   the LivingWhites devices shouldn't be defined as supporting color
				#   or variable color temperature.  But if, for some reason, they are,
				#   the code below should handle the call.
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device request status: (Unable to display action data) ", exc_info=True)


				self.doErrorLog("The \"{}\" device does not support color. The requested change was not applied.".format(device.name))

			##### REQUEST STATUS #####
			elif command == indigo.kDeviceAction.RequestStatus:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device request status: Unable to display action data", exc_info=True)
				# Log the new brightness.
				if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" status request (received: {})".format( device.name, device.states['brightnessLevel']))

		#
		# -- On/Off Only Device --
		#
		elif theType == "hueOnOffDevice":
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"Command is {}, On/Off device is {}".format(command, theId))

			##### TURN ON #####
			if command == indigo.kDeviceAction.TurnOn:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device on:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device on: Unable to display action data", exc_info=True)
				# Turn it on.
				self.doOnOff(device, True)

			##### TURN OFF #####
			elif command == indigo.kDeviceAction.TurnOff:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device off:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device off: Unable to display action data", exc_info=True)
				# Turn it off by setting the brightness to minimum.
				self.doOnOff(device, False)

			##### TOGGLE #####
			elif command == indigo.kDeviceAction.Toggle:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device toggle:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device toggle: Unable to display action data", exc_info=True)
				if currentOnState :
					# It's on. Turn it off.
					self.doOnOff(device, False)
				else:
					# It's off. Turn it on.
					self.doOnOff(device, True)

			##### SET BRIGHTNESS #####
			elif command == indigo.kDeviceAction.SetBrightness:
				# This command should never be sent to this type of device because
				#   the On/Off devices shouldn't be defined as a dimmable device
				#   But if, for some reason, they are, the code below should handle the call.
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device set brightness:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device set brightness: Unable to display action data", exc_info=True)
				brightnessLevel = int(action.actionValue)
				if brightnessLevel > 0:
					# Turn it on.
					self.doOnOff(device, True)
				else:
					# Turn it off.
					self.doOnOff(device, False)

			##### BRIGHTEN BY #####
			elif command == indigo.kDeviceAction.BrightenBy:
				# This command should never be sent to this type of device because
				#   the On/Off devices shouldn't be defined as a dimmable device
				#   But if, for some reason, they are, the code below should handle the call.
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device increase brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device increase brightness by: Unable to display action data", exc_info=True)
				brightnessLevel = int(action.actionValue)
				# If brightnessLevel (i.e. amount to brighten by) is greater than 0, turn on the device.
				if brightnessLevel > 0:
					# Turn it on.
					self.doOnOff(device, True)

			##### DIM BY #####
			elif command == indigo.kDeviceAction.DimBy:
				# This command should never be sent to this type of device because
				#   the On/Off devices shouldn't be defined as a dimmable device
				#   But if, for some reason, they are, the code below should handle the call.
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device decrease brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device decrease brightness by: Unable to display action data", exc_info=True)
				brightnessLevel = int(action.actionValue)
				# If brightnessLevel (i.e. amount to dim by) is greater than 0, turn off the device.
				if brightnessLevel > 0:
					# Turn it off.
					self.doOnOff(device, False)

			##### SET COLOR LEVELS #####
			elif command == indigo.kDimmerRelayAction.SetColorLevels:
				# This command should never be sent to this type of device because
				#   the On/Off devices shouldn't be defined as supporting color
				#   or variable color temperature.  But if, for some reason, they are,
				#   the code below should handle the call.
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device set color:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device set color: Unable to display action data", exc_info=True)

				self.doErrorLog("The \"{}\" device does not support color. The requested change was not applied.".format(device.name))

			##### REQUEST STATUS #####
			elif command == indigo.kDeviceAction.RequestStatus:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device request status: Unable to display action data", exc_info=True)
				# Log the new brightness.
				if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" status request (received: {})".format(device.name, device.states['onOffState']))

			#### CATCH ALL #####
			else:
				self.indiLOG.log(20,"Unhandled command \"{}\"" .format(command))
			pass

		#
		# -- Hue Group --
		#
		if theType== "hueGroup":
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"Command is {}, On/Off Group is {}".format(command, theId))

			##### TURN ON #####
			if command == indigo.kDeviceAction.TurnOn:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device on:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device on: Unable to display action data", exc_info=True)
				# Turn it on.
				self.doOnOff(device, True)

			##### TURN OFF #####
			elif command == indigo.kDeviceAction.TurnOff:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device off:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device off: Unable to display action data", exc_info=True)
				# Turn it off by setting the brightness to minimum.
				self.doOnOff(device, False)

			##### TOGGLE #####
			elif command == indigo.kDeviceAction.Toggle:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device toggle:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device toggle: Unable to display action data", exc_info=True)
				if currentOnState :
					# It's on. Turn it off.
					self.doOnOff(device, False)
				else:
					# It's off. Turn it on.
					self.doOnOff(device, True)

			##### SET BRIGHTNESS #####
			elif command == indigo.kDeviceAction.SetBrightness:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device set brightness:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device set brightness: Unable to display action data", exc_info=True)
				brightnessLevel = int(round(action.actionValue * 255.0 / 100.0))
				# Set the new brightness level on the bulb.
				self.doBrightness(device, brightnessLevel)

			##### BRIGHTEN BY #####
			elif command == indigo.kDeviceAction.BrightenBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device increase brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device increase brightness by: Unable to display action data ", exc_info=True)
				brightnessLevel = currentBrightness + action.actionValue
				if brightnessLevel > 100:
					brightnessLevel = 100
				# Set the new brightness level on the bulb.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### DIM BY #####
			elif command == indigo.kDeviceAction.DimBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device decrease brightness by:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(30,"device decrease brightness by: Unable to display action data ", exc_info=True)
				brightnessLevel = currentBrightness - action.actionValue
				if brightnessLevel < 0:
					brightnessLevel = 0
				# Set the new brightness level on the bulb.
				self.doBrightness(device, int(round(brightnessLevel * 255.0 / 100.0)))

			##### SET COLOR LEVELS #####
			elif command == indigo.kDimmerRelayAction.SetColorLevels:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device request status: Unable to display action data", exc_info=True)

				actionColorVals = action.actionValue

				# Construct a list of channel keys that are possible for what this device
				# supports. It may not support RGB or may not support white levels, for
				# example, depending on how the device's properties (SupportsColor, SupportsRGB,
				# SupportsWhite, SupportsTwoWhiteLevels, SupportsWhiteTemperature) have
				# been specified.
				channelKeys= list()
				if device.supportsRGB:
					channelKeys.extend(['redLevel', 'greenLevel', 'blueLevel'])
				if device.supportsWhiteTemperature:
					channelKeys.extend(['whiteTemperature', 'whiteLevel'])
				redLevel = 0
				greenLevel = 0
				blueLevel = 0
				whiteLevel = 0
				colorTemp = 0

				# Enumerate through the possible color channels and extract each
				# value from the actionValue (actionColorVals).
				for channel in channelKeys:
					if channel in actionColorVals:
						channelValue = float(actionColorVals[channel])
						channelValueByte = int(round(channelValue / self.rgbIndigoMax * self.rgbmaxAPi1))

						if channel in device.states:
							if channel == "redLevel":
								redLevel = channelValueByte
							elif channel == "greenLevel":
								greenLevel = channelValueByte
							elif channel == "blueLevel":
								blueLevel = channelValueByte
							elif channel == "whiteLevel":
								whiteLevel = channelValueByte
							elif channel == "whiteTemperature":
								# The Indigo 7 interface allows users to select color temperature
								#   values over 6500 and (with Indigo 7.0) below 2000. Correct
								#   out of range values here.
								# The "brightness" variable contains the color temperature value in this case.
								if channelValue > 6500.0:
									channelValue = 6500.0
								if channelValue < 2000.0:
									channelValue = 2000.0
								colorTemp = channelValue

				# The "Set RGBW Levels" action in Indigo 7.0 can have Red, Green, Blue and White levels, as well as
				#   White Temperature for devices that support both RGB and White levels (even if the device doesn't
				#   support simultaneous RGB and W settings).  We have to, therefor, make assumptions based on which
				#   keys are passed and what values are in those keys.
				#
				# Start with whiteTemperature.  If it was the only key passed, the user is making changes to the
				#   light via the Indigo UI.
				if device.supportsWhiteTemperature and actionColorVals.get('whiteTemperature', None) is not None:
					if actionColorVals.get('whiteLevel', None) is None and actionColorVals.get('redLevel', None) is None and actionColorVals.get('greenLevel', None) is None and actionColorVals.get('blueLevel', None) is None:
						# Since the whiteLevel was not sent, use the existing brightness as the whiteLevel.
						self.doColorTemperature(device, colorTemp, int(round(currentBrightness * 255.0 / 100.0)))
					# If both whiteTemperature and whiteLevel keys were sent at the same time, the Indigo Set RGBW
					#    Levels action is being used, in which case, we still want to use the color temperature method,
					#    but use the whiteLevel as the brightness instead of the current brightness.
					elif actionColorVals.get('whiteLevel', None) is not None and float(actionColorVals.get('whiteLevel')) > 0:
						self.doColorTemperature(device, colorTemp, whiteLevel)
				# If the user is trying to set color temperature on an older LightStrip that doesn't support color
				#   temperature, let them know in the error log.
				elif not device.supportsWhiteTemperature and actionColorVals.get('whiteTemperature', None) is not None:
					self.doErrorLog("The \"{}\" device does not support color temperature. The requested change was not applied.".format(device.name))
				# Now see if we're only being sent whiteLevel.  If so, the White level slider in the Indigo UI is being
				#   used.  Treat the white level like an inverse saturation slider (100 = zero saturation).
				elif actionColorVals.get('whiteLevel', None) is not None and actionColorVals.get('redLevel', None) is None and actionColorVals.get('greenLevel', None) is None and actionColorVals.get('blueLevel', None) is None:
					newSaturation = 255 - whiteLevel	# whiteLevel is already on the 0-255 scale here, like the sibling branches
					if newSaturation < 0:
						newSaturation = 0
					if device.supportsRGB:
						self.doHSB(device, min(65535, int(round(device.states['hue'] * 182.04))), newSaturation, int(round(currentBrightness * 255.0 / 100.0)))	# hue state is 0-360 degrees; doHSB expects 0-65535
					else:
						self.doErrorLog("The \"{}\" device does not support color. The requested change was not applied.".format(device.name))
				# If we're not changing color temperature or saturation (white level), use RGB.
				else:
					if device.supportsRGB:
						self.doRGB(device, redLevel, greenLevel, blueLevel)
					else:
						self.doErrorLog("The \"{}\" device does not support color. The requested change was not applied.".format(device.name))

			##### REQUEST STATUS #####
			elif command == indigo.kDeviceAction.RequestStatus:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device request status: Unable to display action data", exc_info=True)
				# Log the new brightness.
				if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" status request (received: {})".format( device.name, device.states['brightnessLevel']))

			#### CATCH ALL #####
			else:
				self.indiLOG.log(20,"Unhandled command \"{}\"" .format(command))
				self.getGroupStatus(device.id)
			return

		#
		# -- Hue Attribute Controller --
		#
		elif theType == "hueAttributeController":
			attributeToControl = device.pluginProps.get('attributeToControl', None)
			rate = device.pluginProps.get('rate', "")
			onLevel = device.pluginProps.get('defaultOnLevel', "")


			# Define the control destination device object and related variables.
			bulbDevice = indigo.devices[int(theId)]
			bulbDeviceProps = bulbDevice.pluginProps
			brightnessLevel = int(bulbDevice.states.get('brightnessLevel', 0))
			saturation = bulbDevice.states.get('saturation', 0)
			hue = bulbDevice.states.get('hue', 0)
			colorRed = bulbDevice.states.get('colorRed', 0)
			colorGreen = bulbDevice.states.get('colorGreen', 0)
			colorBlue = bulbDevice.states.get('colorBlue', 0)
			colorTemp = bulbDevice.states.get('colorTemp', 2000)
			# Convert attribute scales to work with the doHSB method.
			brightnessLevel = int(round(brightnessLevel * 255.0 / 100.0))
			saturation = int(round(saturation * 255.0 / 100.0))
			hue = int(hue * 182.0)

			logChanges =  (self.pluginPrefs['logAnyChanges'] == "yes")   or   self.trackSpecificDevice == bulbDevice.id   or   (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and bulbDevice.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:	sendLog = 20
			else: 										sendLog = self.sendDeviceUpdatesTo

			if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device set attribute:{}\n; attributeToControl:{}, current brightnessLevel:{} .. {}".format(str(action), attributeToControl, brightnessLevel, bulbDevice.states.get('brightnessLevel', 0)) )


			if attributeToControl is None:
				self.doErrorLog("Hue Attribute Controller \"{}\" has no Attribute to Control specified. Action ignored.".format(device.name))
				return

			if rate == "":
				# If a ramp rate wasn't specified, set to -1 to use default rate.
				rate = -1
			else:
				# If it was specified, make sure it's a number. If not, set to default.
				try:
					rate = float(rate)
					if rate < 0 or rate > 540:
						# If the rate is less than 0 or greater than 540, that's an invalid value. Use default.
						rate = -1
				except Exception:
					self.indiLOG.log(30,"Invalid rate", exc_info=True)
					rate = -1

			if onLevel == "":
				# Default on level wasn't specified.  Use 100% as default.
				onLevel = 100
			else:
				# If it was specified, make sure it's a number. If not, set to 100% as default.
				try:
					onLevel = int(onLevel)
					if onLevel < 1 or onLevel > 100:
						# If the on level doesn't make sense, set it to 100%.
						onLevel = 100
				except Exception:
					onLevel = 100
			convertedOnLevel = onLevel

			if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"Command is {}, Bulb device ID is{}" .format(command, theId))

			##### TURN ON #####
			if command == indigo.kDeviceAction.TurnOn:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device on:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device on: Unable to display action data", exc_info=True)
				# Set the destination attribute to maximum.
				if attributeToControl == "hue":
					# Hue
					#   (65535 is the maximum value allowed by Hue and represents a hue of 360 degrees).
					# Convert onLevel to valid hue number.
					convertedOnLevel = int(onLevel / 100.0 * 360.0 * 182.0)
					self.doHSB(bulbDevice, convertedOnLevel, saturation, brightnessLevel, rate)
				elif attributeToControl == "saturation":
					# Saturation
					#   (255 is the maximum value allowed by Hue).
					# Convert onLevel to valid saturation number.
					convertedOnLevel = int(onLevel * 255.0 / 100.0)
					self.doHSB(bulbDevice, hue, convertedOnLevel, brightnessLevel, rate)
				elif attributeToControl == "colorRed":
					# RGB (Red)
					#   (255 is the maximum value allowed).
					# Convert onLevel to valid RGB number.
					convertedOnLevel = int(onLevel * 255.0 / 100.0)
					self.doRGB(bulbDevice, convertedOnLevel, colorGreen, colorBlue, rate)
				elif attributeToControl == "colorGreen":
					# RGB (Green)
					#   (255 is the maximum value allowed).
					# Convert onLevel to valid RGB number.
					convertedOnLevel = int(onLevel * 255.0 / 100.0)
					self.doRGB(bulbDevice, colorRed, convertedOnLevel, colorBlue, rate)
				elif attributeToControl == "colorBlue":
					# RGB (Blue)
					#   (255 is the maximum value allowed).
					# Convert onLevel to valid RGB number.
					convertedOnLevel = int(onLevel * 255.0 / 100.0)
					self.doRGB(bulbDevice, colorRed, colorGreen, convertedOnLevel, rate)
				elif attributeToControl == "colorTemp":
					# Color Temperature
					#   (6500 K is the highest value allowed).
					# Convert onLevel to valid color temperature number.
					convertedOnLevel = int(onLevel / 100.0 * 4500 + 2000)
					self.doColorTemperature(bulbDevice, convertedOnLevel, brightnessLevel, rate)
				# Update the virtual dimmer device.
				self.updateDeviceState(device, 'brightnessLevel', onLevel)

			##### TURN OFF #####
			elif command == indigo.kDeviceAction.TurnOff:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device off:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device off: Unable to display action data", exc_info=True)
				# Set the destination attribute to minimum.
				if attributeToControl == "hue":
					# Hue
					#   (0 is the minimum value allowed by Hue and represents a hue of 0 degrees).
					self.doHSB(bulbDevice, 0, saturation, brightnessLevel, rate)
				elif attributeToControl == "saturation":
					# Saturation
					#   (0 is the minimum value allowed by Hue).
					self.doHSB(bulbDevice, hue, 0, brightnessLevel, rate)
				elif attributeToControl == "colorRed":
					# RGB (Red)
					#   (0 is the minimum value allowed).
					self.doRGB(bulbDevice, 0, colorGreen, colorBlue, rate)
				elif attributeToControl == "colorGreen":
					# RGB (Green)
					#   (0 is the minimum value allowed).
					self.doRGB(bulbDevice, colorRed, 0, colorBlue, rate)
				elif attributeToControl == "colorBlue":
					# RGB (Blue)
					#   (0 is the minimum value allowed).
					self.doRGB(bulbDevice, colorRed, colorGreen, 0, rate)
				elif attributeToControl == "colorTemp":
					# Color Temperature
					#   (2000 K is the lowest value allowed).
					self.doColorTemperature(bulbDevice, 2000, brightnessLevel, rate)
				# Update the virtual dimmer device.
				self.updateDeviceState(device, 'brightnessLevel', 0)

			##### TOGGLE #####
			elif command == indigo.kDeviceAction.Toggle:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device toggle:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device toggle: Unable to display action data", exc_info=True)
				# Set the destination attribute to either maximum or minimum.
				if attributeToControl == "hue":
					# Hue
					#   (0 or 65535)
					if currentOnState :
						# It's something other than 0. Turn it off by setting the value to minimum.
						self.doHSB(bulbDevice, 0, saturation, brightnessLevel, rate)
					else:
						# It's 0. Turn it on by setting the value to maximum.
						# Convert onLevel to valid hue number.
						convertedOnLevel = int(onLevel / 100.0 * 360.0 * 182.0)
						self.doHSB(bulbDevice, convertedOnLevel, saturation, brightnessLevel, rate)
				elif attributeToControl == "saturation":
					# Saturation
					#   (0 to 255)
					if currentOnState :
						# It's something other than 0. Turn it off by setting the value to minimum.
						self.doHSB(bulbDevice, hue, 0, brightnessLevel, rate)
					else:
						# It's 0. Turn it on by setting the value to maximum.
						# Convert onLevel to valid saturation number.
						convertedOnLevel = int(onLevel * 255.0 / 100.0)
						self.doHSB(bulbDevice, hue, convertedOnLevel, brightnessLevel, rate)
				elif attributeToControl == "colorRed":
					# RGB (Red)
					#   (0 to 255)
					if currentOnState :
						# It's something other than 0. Turn it off by setting the value to minimum.
						self.doRGB(bulbDevice, 0, colorGreen, colorBlue, rate)
					else:
						# It's 0. Turn it on by setting the value to maximum.
						# Convert onLevel to valid RGB number.
						convertedOnLevel = int(onLevel * 255.0 / 100.0)
						self.doRGB(bulbDevice, convertedOnLevel, colorGreen, colorBlue, rate)
				elif attributeToControl == "colorGreen":
					# RGB (Green)
					#   (0 to 255)
					if currentOnState :
						# It's something other than 0. Turn it off by setting the value to minimum.
						self.doRGB(bulbDevice, colorRed, 0, colorBlue, rate)
					else:
						# It's 0. Turn it on by setting the value to maximum.
						# Convert onLevel to valid RGB number.
						convertedOnLevel = int(onLevel * 255.0 / 100.0)
						self.doRGB(bulbDevice, colorRed, convertedOnLevel, colorBlue, rate)
				elif attributeToControl == "colorBlue":
					# RGB (Blue)
					#   (0 to 255)
					if currentOnState :
						# It's something other than 0. Turn it off by setting the value to minimum.
						self.doRGB(bulbDevice, colorRed, colorGreen, 0, rate)
					else:
						# It's 0. Turn it on by setting the value to maximum.
						# Convert onLevel to valid RGB number.
						convertedOnLevel = int(onLevel * 255.0 / 100.0)
						self.doRGB(bulbDevice, colorRed, colorGreen, convertedOnLevel, rate)
				elif attributeToControl == "colorTemp":
					# Color Temperature
					#   (2000 to 6500)
					if currentOnState :
						# It's something other than 0. Turn it off by setting the value to minimum.
						self.doColorTemperature(bulbDevice, 2000, brightnessLevel, rate)
					else:
						# It's 0. Turn it on by setting the value to maximum.
						# Convert onLevel to valid color temperature number.
						convertedOnLevel = int(onLevel / 100.0 * 4500 + 2000)
						self.doColorTemperature(bulbDevice, convertedOnLevel, brightnessLevel, rate)
				# Update the virtual dimmer device.
				if currentOnState :
					self.updateDeviceState(device, 'brightnessLevel', 0)
				else:
					self.updateDeviceState(device, 'brightnessLevel', onLevel)

			##### SET BRIGHTNESS #####
			elif command == indigo.kDeviceAction.SetBrightness:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device set attribute:{}\n; attributeToControl:{}, current brightnessLevel:{}".format(action, attributeToControl, brightnessLevel) )
				except Exception:
					self.indiLOG.log(40,"device set brightness: Unable to display action data", exc_info=True)
				# Set the destination attribute to maximum.
				if attributeToControl == "hue":
					# Hue
					#   (0 to 65535. actionValue will be in the range 0 to 100 though, so convert).
					self.doHSB(bulbDevice, int(round(action.actionValue / 100.0 * 360.0 * 182.0)), saturation, brightnessLevel, rate)
				elif attributeToControl == "saturation":
					# Saturation
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doHSB(bulbDevice, hue, int(round(action.actionValue * 255.0 / 100.0)), brightnessLevel, rate)
				elif attributeToControl == "colorRed":
					# RGB (Red)
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doRGB(bulbDevice, int(round(action.actionValue * 255.0 / 100.0)), colorGreen, colorBlue, rate)
				elif attributeToControl == "colorGreen":
					# RGB (Green)
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doRGB(bulbDevice, colorRed, int(round(action.actionValue * 255.0 / 100.0)), colorBlue, rate)
				elif attributeToControl == "colorBlue":
					# RGB (Blue)
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doRGB(bulbDevice, colorRed, colorGreen, int(round(action.actionValue * 255.0 / 100.0)), rate)
				elif attributeToControl == "colorTemp":
					# Color Temperature
					#   (2000 to 6500. actionValue will be in range 0 to 100 though, so convert).
					self.doColorTemperature(bulbDevice, int(round(action.actionValue / 100.0 * 4500.0 + 2000.0)), brightnessLevel, rate)
				# Update the virtual dimmer device.
				self.updateDeviceState(device, 'brightnessLevel', action.actionValue)

			##### BRIGHTEN BY #####
			elif command == indigo.kDeviceAction.BrightenBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device increase brightness by:{}\n; attributeToControl:{}".format(action, attributeToControl)  )
				except Exception:
					self.indiLOG.log(40,"device increase brightness by: Unable to display action data", exc_info=True)
				# Calculate the new brightness.
				newValue = currentBrightness + action.actionValue
				if newValue > 100:
					newValue = 100
				# Set the destination attribute to maximum.
				if attributeToControl == "hue":
					# Hue
					#   (0 to 65535. actionValue will be in the range 0 to 100 though, so convert).
					self.doHSB(bulbDevice, int(round(newValue / 100.0 * 360.0 * 182.0)), saturation, brightnessLevel, rate)
				elif attributeToControl == "saturation":
					# Saturation
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doHSB(bulbDevice, hue, int(round(newValue * 255.0 / 100.0)), brightnessLevel, rate)
				elif attributeToControl == "colorRed":
					# RGB (Red)
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doRGB(bulbDevice, int(round(newValue * 255.0 / 100.0)), colorGreen, colorBlue, rate)
				elif attributeToControl == "colorGreen":
					# RGB (Green)
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doRGB(bulbDevice, colorRed, int(round(newValue * 255.0 / 100.0)), colorBlue, rate)
				elif attributeToControl == "colorBlue":
					# RGB (Blue)
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doRGB(bulbDevice, colorRed, colorGreen, int(round(newValue * 255.0 / 100.0)), rate)
				elif attributeToControl == "colorTemp":
					# Color Temperature
					#   (2000 to 6500. actionValue will be in range 0 to 100 though, so convert).
					self.doColorTemperature(bulbDevice, int(round(newValue / 100.0 * 4500.0 + 2000.0)), brightnessLevel, rate)
				# Update the virtual dimmer device.
				self.updateDeviceState(device, 'brightnessLevel', newValue)

			##### DIM BY #####
			elif command == indigo.kDeviceAction.DimBy:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device decrease brightness by:{}\n; attributeToControl:{}".format(action, attributeToControl) )
				except Exception:
					self.indiLOG.log(40,"device decrease brightness by: Unable to display action data", exc_info=True)
				# Calculate the new brightness.
				newValue = currentBrightness - action.actionValue
				if newValue < 0:
					newValue = 0
				# Set the destination attribute to maximum.
				if attributeToControl == "hue":
					# Hue
					#   (0 to 65535. actionValue will be in the range 0 to 100 though, so convert).
					self.doHSB(bulbDevice, int(round(newValue / 100.0 * 360.0 * 182.0)), saturation, brightnessLevel, rate)
				elif attributeToControl == "saturation":
					# Saturation
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doHSB(bulbDevice, hue, int(round(newValue * 255.0 / 100.0)), brightnessLevel, rate)
				elif attributeToControl == "colorRed":
					# RGB (Red)
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doRGB(bulbDevice, int(round(newValue * 255.0 / 100.0)), colorGreen, colorBlue, rate)
				elif attributeToControl == "colorGreen":
					# RGB (Green)
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doRGB(bulbDevice, colorRed, int(round(newValue * 255.0 / 100.0)), colorBlue, rate)
				elif attributeToControl == "colorBlue":
					# RGB (Blue)
					#   (0 to 255. actionValue will be in the range 0 to 100 though, so convert).
					self.doRGB(bulbDevice, colorRed, colorGreen, int(round(newValue * 255.0 / 100.0)), rate)
				elif attributeToControl == "colorTemp":
					# Color Temperature
					#   (2000 to 6500. actionValue will be in range 0 to 100 though, so convert).
					self.doColorTemperature(bulbDevice, int(round(newValue / 100.0 * 4500.0 + 2000.0)), brightnessLevel, rate)
				# Update the virtual dimmer device.
				self.updateDeviceState(device, 'brightnessLevel', newValue)

			##### REQUEST STATUS #####
			elif command == indigo.kDeviceAction.RequestStatus:
				try:
					if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"device request status:\n{}".format(action) )
				except Exception:
					self.indiLOG.log(40,"device request status: Unable to display action data", exc_info=True)
				# This actually requests the status of the virtual dimmer device's destination Hue device/group.
				# Show the current virtual dimmer level in the log.  There will likely be a delay for
				#   the destination Hue device status, so we're not going to wait for that status update.
				#   We'll just return the current virtual device brightness level in the log.
				self.indiLOG.log(20,"\"{}\" status request (currently:{})".format(device.name, currentBrightness))

			#### CATCH ALL #####
			else:
				self.indiLOG.log(20,"Unhandled Hue Attribute Controller command \"{}\"".format(command))


		#self.sleep(2) # give the bridge a little time to get done, before we check the new status
		#self.indiLOG.log(20,"requesting  status after action ")
		self.getBulbStatus(device.id, verbose = False)

		return


	# Sensor enable / disable
	######################
	########################################
	def actionEnableDisableSensor(self, actions=None, typeId="", devId=0):
		"""
		Action callback that delegates sensor enable/disable to menuEnableDisableSensor.

		Args:
		    actions (indigo.actionGroup, default None): the Indigo action object containing action parameters
		    typeId (str, default ""): the device or action type identifier string
		    devId (int, default 0): the Indigo device ID

		Returns:
		    None
		"""
		try:
			valuesDict = actions.props
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting actionEnableDisableSensor with {}.".format(valuesDict))
			self.menuEnableDisableSensor(valuesDict=valuesDict, typeId="", devId=0)
		except Exception:
			self.indiLOG.log(30,"actionEnableDisableSensor  Unable to display action", exc_info=True)
		return actions


	######################
	########################################
	def menuEnableDisableSensor(self, valuesDict, typeId="", devId=0):
		"""
		Enable or disable a sensor on the Hue bridge via HTTP PUT or V2 API call.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    devId (int, default 0): the Indigo device ID

		Returns:
		    indigo.Dict: updated valuesDict
		"""
		hubNumber = "0"	# default so the resetBridgeBusy below can't hit an unassigned name
		try:
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting actionEnableDisableSensor with {}.".format(valuesDict))
			deviceId  = int(valuesDict.get('sensorId', 0))
			onOff     = valuesDict.get('onOff', "")
			if onOff not in ['on','off']:
				if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(30,"actionEnableDisableSensor bad onoff command {}.".format(onOff))
				return valuesDict

			if True:
				device = self.deviceCopiesFromIndigo[deviceId]
				devSensorId = device.states.get('id_v1', "").split('/')[-1]

				hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
				if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"menuEnableDisableSensor paired:{}".format(paired))
				if not paired: return valuesDict

				if self.apiVersion[hubNumber] == "1":
	
					command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/sensors/{}/config".format(ipAddress, self.hostIds[hubNumber], devSensorId)
					if onOff == 'on':
						requestData = json.dumps({ "on": True})
					else:
						requestData = json.dumps({ "on": False})
					if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Sending URL request: {}, data:{}".format(command, requestData))
					try:
						self.setBridgeBusy(hubNumber, command,calledFrom="menuEnableDisableSensor")
						r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
						self.resetBridgeBusy(hubNumber, command, len(r.content))
					except requests.exceptions.Timeout:
						self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(3)".format(ipAddress, kTimeout))
						# Don't display the error if it's been displayed already.
						self.resetBridgeBusy(hubNumber, "", 0)
						return valuesDict
					except requests.exceptions.ConnectionError:
						self._createBridgeSession(hubNumber, force=True)   # drop stale connection
						self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
						self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(4)".format(ipAddress))
						# Don't display the error if it's been displayed already.
						self.resetBridgeBusy(hubNumber, "", 0)
						return valuesDict
					response = r.content   # raw body, so the except below can report a non-JSON reply
					try:
						response = json.loads(r.content)
						if "success" in response[0]:
							if self.decideMyLog("SendCommandsToBridge"):
								self.indiLOG.log(self.sendDeviceUpdatesTo,"send {} to \"{}\" returned:OK".format(onOff, device.name ))
						else:
								self.indiLOG.log(20,"send {} to \"{}\" returned:{}".format(onOff, device.name, response ))
					except Exception as e:
						self.doErrorLog("Failed to switch {}. on/off, error:{}, Bridge response:{}".format(device.name,e , response), key="switchFail-"+str(device.name))
						self.resetBridgeBusy(hubNumber, "", 0)
					return valuesDict
	
				else:  # apiv2 
					# must get service not device 
					requestData = { 'enabled':onOff=="on"}
					self.prepHpptCallV2(hubNumber, device, requestData )
					return valuesDict



			self.indiLOG.log(30,"actionEnableDisableSensor no matching device found, {}".format(valuesDict))
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		self.resetBridgeBusy(hubNumber, "", 0)
		return valuesDict

	# loopDelayedAction
	########################################
	def loopDelayedAction(self):
		"""
		Thread loop that executes queued delayed device state updates and commands at their scheduled times.

		Returns:
		    None
		"""
		try:
			while self.delayedActionThread['status'] == "run":
				self.sleep(0.5)
				deleteActions = False
				while not self.delayedActionThread['actions'].empty():
					action = self.delayedActionThread['actions'].get()
					if deleteActions:
						self.indiLOG.log(20,"loopDelayedAction: deleting action:{}  ".format(action))
						continue
					if time.time() - action['executionTime'] < 0:
						self.delayedActionThread['actions'].put(action)
						self.sleep(0.3)
						#self.indiLOG.log(20,"waiting for proper time for action:{} ".format(action))
						continue
					if "devid" in action:
						devid = action['devid']
						state = action['state']
						value = action['value']
						uiValue = action.get("uiValue",None)
						uiImage = action.get("uiImage",None)
						device = self.deviceCopiesFromIndigo.get(devid, None)
						if device is not None:
							if str(device.states[state]) != str(value):
								#if state == "onOffState": self.indiLOG.log(20,">>onOffState act {:35} v:{:5}, ui:{} ".format(device.name[:35] , value, uiValue))
								self.updateDeviceState(device, state, value, uiValue=uiValue, uiImage=uiImage)
								self.deviceCopiesFromIndigo[device.id] = self.getIndigoDevice(device.id, calledFrom="loopDelayedAction")
								
					if "stopListener" in action:
						# typed delayed action (replaces the old exec("self.stop_listener(" + param + ")") which
						# passed the hub as an int and silently no-op'd); runs ~0.5s later on this thread
						try: self.stop_listener(action["stopListener"], reason="bridge disabled")
						except Exception:
							self.indiLOG.log(30,"", exc_info=True)

					if "getGroupV1Data" in action:
						devId = action['getGroupV1Data']
						if action.get('token') == self._latestGroupActionToken.get(devId):
							self.getGroupStatus(devId)

					if "calculateGroupColor" in action:
						devId = action['calculateGroupColor']
						if action.get('token') == self._latestGroupActionToken.get(devId):
							self.calculateGroupColor(devId)

					if "compareGroupCalculations" in action:
						devId = action['compareGroupCalculations']
						if action.get('token') == self._latestGroupActionToken.get(devId):
							self.compareGroupCalculations(devId, noPropagate=action.get('noPropagate', False))

					if "resendV2Command" in action:
						# resend a V2 command the bridge dropped with "command queue is full" (see doApiV2httpCall)
						a = action["resendV2Command"]
						dev = self.deviceCopiesFromIndigo.get(a.get("devid"), "")
						if dev is None: dev = ""
						self.doApiV2httpCall(a["hubNumber"], a["endpoint"], device=dev, commandType=a.get("commandType", "put"), requestData=a["requestData"], triesLeft=a.get("triesLeft", 0))

					if "deleteCommands" in action:
						self.indiLOG.log(20,"loopDelayedAction deleting current actions  ")
						deleteActions = True

		except Exception:
			pass
		return

	# startDimmerThread
	########################################
	def startDimmerThread(self):
		"""
		Create and start the background thread for continuous brightening and dimming.

		Returns:
		    None
		"""
		try:
			self.dimmerThread = dict()
			self.dimmerThread['status']  = "run"
			self.dimmerThread['thread']  = threading.Thread(name='brighteningAndDimmingDevices', target=self.brighteningAndDimmingDevices)
			self.dimmerThread['thread'].start()
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return

	# startdelayedActionThreads
	########################################
	def startdelayedActionThreads(self):
		"""
		Create and start the background thread for executing delayed actions.

		Returns:
		    None
		"""
		try:
			self.delayedActionThread = dict()
			self.delayedActionThread['status']  = "run"
			self.delayedActionThread['actions']  = queue.Queue()
			self.delayedActionThread['thread']  = threading.Thread(name='loopDelayedAction', target=self.loopDelayedAction)
			self.delayedActionThread['thread'].start()
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return


	######################
	########################################
	def menuDeleteSensor(self, valuesDict, typeId="", devId=0):
		"""
		Delete a sensor from the Hue bridge by delegating to menuDeleteDevice with sensor parameters.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    devId (int, default 0): the Indigo device ID

		Returns:
		    indigo.Dict: updated valuesDict
		"""
		try:
			self.menuDeleteDevice(valuesDict, 'sensorId', 'sensors', kSwitchTypeIDs)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return valuesDict


	######################
	########################################
	def menuDeleteLight(self, valuesDict, typeId="", devId=0):
		"""
		Delete a light from the Hue bridge by delegating to menuDeleteDevice with light parameters.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    devId (int, default 0): the Indigo device ID

		Returns:
		    indigo.Dict: updated valuesDict
		"""
		try:
			self.menuDeleteDevice(valuesDict, 'bulbId', 'lights', kLightDeviceTypeIDs)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return valuesDict


	######################
	########################################
	def menuDeleteDevice(self, valuesDict, tag, devType, listOfDevices):
		"""
		Send HTTP DELETE to the Hue bridge to remove a device by type and ID.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    tag (str): log or prefix tag string for naming or labeling
		    devType (str): the Hue device type category string (e.g. 'lights', 'sensors')
		    listOfDevices (list): list of Indigo device IDs to process

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		hubNumber = "0"	# default so the resetBridgeBusy below can't hit an unassigned name
		try:
			self.indiLOG.log(10,"Starting menuDelete{} with {}.".format(devType, valuesDict))
			deviceId  = int(valuesDict.get(tag, ""))

			device = self.deviceCopiesFromIndigo[deviceId]
			ID = device.states.get('id_v1',"").split('/')[-1]
			

			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			#if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"valuesDict is {}".format(valuesDict))

			if self.apiVersion[hubNumber] == "1": 

				command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/{}/{}".format(ipAddress, self.hostIds[hubNumber], devType, ID)
				self.setBridgeBusy(hubNumber, command,calledFrom="menuDeleteDevice")
				if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Sending URL request: {}".format(command))
				try:
					r = self._getBridgeSession(hubNumber).delete(command, data="", timeout=kTimeout)
					self.resetBridgeBusy(hubNumber, command, len(r.content))
				except requests.exceptions.Timeout:
					self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(5)".format(ipAddress, kTimeout))
					# Don't display the error if it's been displayed already.
					self.resetBridgeBusy(hubNumber, "", 0)
					return valuesDict
				except requests.exceptions.ConnectionError:
					self._createBridgeSession(hubNumber, force=True)   # drop stale connection
					self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
					self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(6)".format(ipAddress))
					# Don't display the error if it's been displayed already.
					self.resetBridgeBusy(hubNumber, "", 0)
					return valuesDict
				response = r.content   # raw body, so the except below can report a non-JSON reply
				try:
					response = json.loads(r.content)
					if "success" in response[0]:
						self.indiLOG.log(20,"send  returned:OK.. {}".format(response ))
					else:
						self.indiLOG.log(20,"send returned:{}".format(response ))
				except Exception as e:
					self.doErrorLog("Failed to delete {}  error:{}, Bridge response:{}".format(tag, e, response), key="deleteFail-"+str(tag))
				self.resetBridgeBusy(hubNumber, "", 0)
				return valuesDict

			else:
				requestData = dict()
					
				return self.prepHpptCallV2(hubNumber, device, requestData, commandType='delete' )

			self.indiLOG.log(30,"menuDelete{} no matching device found, {}".format(devType, valuesDict))
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		self.resetBridgeBusy(hubNumber, "", 0)
		return valuesDict


	######################
	########################################
	def menuRenameSensorDevice(self, valuesDict, typeId="", devId=0):
		"""
		Rename a sensor on the Hue bridge and update its name in Indigo.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    devId (int, default 0): the Indigo device ID

		Returns:
		    indigo.Dict: updated valuesDict
		"""
		try:
			tag = "sensors"
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(30,"Starting rename{} with {}.".format(tag, valuesDict))
			newName     = valuesDict.get('newName'+tag, "")
			if newName == "":
				if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(30,"rename{} bad newName command {}.".format(tag, newName))
				return valuesDict
			indigoId  		= int(valuesDict.get('sensorId', 0))
			if valuesDict['removePrefixsensors']:	removePrefix = "Hue_{}_".format(self.pluginPrefs.get('sensorPrefix',kDefaultPluginPrefs['sensorPrefix']))
			else:							 		removePrefix = ""
			stdPrefix = "Hue_{}_".format(self.pluginPrefs.get('sensorPrefix',kDefaultPluginPrefs['sensorPrefix']))
			self.execRename(tag, indigoId, newName, removePrefix, stdPrefix)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return valuesDict


	######################
	########################################
	def menuRenameLightsDevice(self, valuesDict, typeId="", devId=0):
		"""
		Rename a light on the Hue bridge and update its name in Indigo.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    devId (int, default 0): the Indigo device ID

		Returns:
		    indigo.Dict: updated valuesDict
		"""
		try:
			tag = "lights"
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting rename{} with {}.".format(tag, valuesDict))
			newName     = valuesDict.get('newName'+tag, "")
			if newName == "":
				if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(30,"rename{} bad newName command {}.".format(tag, newName))
				return valuesDict
			indigoId  		= int(valuesDict.get('bulbId', 0))
			if valuesDict['removePrefixlights']: 	removePrefix = "Hue_{}_".format(self.pluginPrefs.get('lightPrefix',kDefaultPluginPrefs['lightPrefix']))
			else:									removePrefix = ""
			stdPrefix = "Hue_{}_".format(self.pluginPrefs.get('lightPrefix',kDefaultPluginPrefs['lightPrefix']))
			self.execRename(tag, indigoId, newName, removePrefix, stdPrefix)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return valuesDict

	######################
	########################################
	def execRename(self, tag, indigoId, newName, removePrefix, stdPrefix):
		"""
		Send HTTP PUT to the Hue bridge to rename a device and log the result.

		Args:
		    tag (str): log or prefix tag string for naming or labeling
		    indigoId (int): the Indigo device ID
		    newName (str): the new name to apply to the device
		    removePrefix (str): prefix substring to strip from the current name
		    stdPrefix (str): standard prefix to prepend to the new name

		Returns:
		    None
		"""
		hubNumber = "0"	# default so the resetBridgeBusy below can't hit an unassigned name
		try:
			if True:
				if indigoId not in self.deviceCopiesFromIndigo:				return
				device = self.deviceCopiesFromIndigo[indigoId]
				hueId = device.states.get('id_v1').split("/")[-1]
				hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
				oldName = self.allV1Data[hubNumber][tag][hueId]['name']

				#check if we need to shorten name, max len = 32, if std name: Hue_light
				newName = newName.strip()
				if len(newName) > 32 or removePrefix !="":
					xName = copy.copy(newName)
					if xName.find(stdPrefix) == 0:
						xName = xName.split(stdPrefix)[1]  # remove:  Hue_tag_Bridge#_Id#_
						if xName.find("_") >-1:  # remove bridge#_
							xName = xName[xName.find("_")+1:]
						if xName.find("_") >-1: # remove id#_
							xName = xName[xName.find("_")+1:]
						newName = xName[-32:].strip()
						if len(newName) > 32: self.indiLOG.log(30,"rename device:\"{}\", new name:\"{}\", is too long, max len is 32 char, reduced to:\"{}\".".format(device.name, newName, xName))
						else:				  self.indiLOG.log(30,"rename device:\"{}\", new name:\"{}\", remove std tag, changed to :\"{}\".".format(device.name, newName, xName))
					elif len(newName) > 32:
							self.indiLOG.log(30,"rename device for:{}, new name:{}, is too long, max len is 32 char".format(device.name, newName))
							return

				command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/{}/{}/".format(ipAddress, self.hostIds[hubNumber], tag, hueId)
				requestData = json.dumps({ "name": newName})
				if True or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Sending URL request: {}, data:{}".format(command, requestData))
				try:
					self.setBridgeBusy(hubNumber, command,calledFrom="execRename")
					r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
					self.resetBridgeBusy(hubNumber, command, len(r.content))
				except requests.exceptions.Timeout:
					self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(7)".format(ipAddress, kTimeout))
					# Don't display the error if it's been displayed already.
					self.resetBridgeBusy(hubNumber, "", 0)
					return
				except requests.exceptions.ConnectionError:
					self._createBridgeSession(hubNumber, force=True)   # drop stale connection
					self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
					self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(8)".format(ipAddress))
					# Don't display the error if it's been displayed already.
					self.resetBridgeBusy(hubNumber, "", 0)
					return
				response = r.content   # raw body, so the except below can report a non-JSON reply
				try:
					response = json.loads(r.content)
					if "success" in response[0]:
						self.indiLOG.log(20,"change: \"{}\" to \"{}\" for \"{}\" Bridge returned:OK".format(oldName, newName, device.name ))
					else:
						self.indiLOG.log(20,"change: \"{}\" to \"{}\" for \"{}\" Bridge returned:{}".format(oldName, newName, device.name, response ))
				except Exception as e:
					self.doErrorLog("Failed to change name \"{}\". error:{}, Bridge response:{}".format(device.name, e, response), key="renameFail-"+str(device.name))
				self.resetBridgeBusy(hubNumber, "", 0)
				return

			self.indiLOG.log(30,"menu rename  no matching device found; {} {}".format( tag,  device.name))
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		self.resetBridgeBusy(hubNumber, "", 0)
		return


	# Sensor Action callback
	######################
	########################################
	def actionControlSensor(self, action, device):
		"""
		Handle sensor action requests, logging ignores for toggle and issuing status requests.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		try:
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting actionControlSensor for device {}. action: {}\n\ndevice: {}".format(device.name, action, device))
		except Exception:
			self.indiLOG.log(30,"Starting actionControlSensor for device {}. Unable to display action or device data".format(device.name), exc_info=True)
		# Get the current sensor value and on-state of the device.
		sensorValue = device.states.get('sensorValue', None)
		sensorOnState = device.states.get('onOffState', None)

		# Act based on the type of device.
		#
		# -- Hue Sensor (Motion, Temperature, Luminance, Switch, Button, etc.) --
		#
		if device.deviceTypeId in kMotionSensorTypeIDs or device.deviceTypeId in kTemperatureSensorTypeIDs or device.deviceTypeId in kLightSensorTypeIDs or device.deviceTypeId in kSwitchTypeIDs:
			sensorId = device.pluginProps.get('sensorId', False)
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Command is {}, Sensor is {}".format(action, sensorId))


			###### TOGGLE ######
			# Ignore turn on/off/toggle requests from clients since this is a read-only sensor.
			if action.sensorAction == indigo.kSensorAction.Toggle:
				self.indiLOG.log(20,"ignored \"{}\" {} request (sensor is read-only)".format(device.name, "toggle"))

			###### STATUS REQUEST ######
			elif action.sensorAction == indigo.kSensorAction.RequestStatus:
				# Query hardware module (device) for its current status here:
				self.indiLOG.log(20,"sent \"{}\" {}".format(device.name, "status request"))
				self.getSensorStatus(device.id)
			# End if/else sensor action checking.
		# End if this is a sensor device.

		return



	########################################
	#     END STANDARD PLUGIN METHODS      #
	########################################



	########################################
	# Custom Methods
	########################################

	# Color Picker Dialog Methods
	#   (based on code from Matt Bendiksen)
	########################################
	#
	# isIntCompat (anything)
	#	Returns True if the passed value can
	#   be converted to an integer. False otherwise.
	# calcRgbHexValsFromRgbLevels (valuesDict)
	#   Calculates RGB Hex values based on
	#   RGB values (0 to 255).
	# calcRgbHexValsFromHsbLevels (valuesDict)
	#   Calculates RGB Hex values based on
	#   HSB values (0 to 360 for hue, 0 to 100 for
	#   saturation).
	# rgbColorPickerUpdated (valuesDict, typeId, devId)
	#   Called every time the color picker color
	#   is changed. Takes the Hex values from
	#   the color picker, converts then assigns
	#   those values to compatible valuesDict
	#   elements.
	# rgbColorFieldUpdated (valuesDict, typeId, devId)
	#   Called by the Set Red/Green/Blue Levels action.
	#   Calls calcRgbHexValsFromRgbLevels and combines
	#   the result into a single valuesDict element.
	# hsbColorFieldUpdated (valuesDict, typeId, devId)
	#   Called by the Set Hue/Saturation/Brightness
	#   action. Calls calcRgbHexValsFromHsbLevels and
	#   combines the result into a single valuesDict
	#   element.
	########################################
	def isIntCompat(self, someValue):
		"""
		Return True if the given value can be converted to an integer without raising an exception.

		Args:
		    someValue (any): the value to test for integer compatibility

		Returns:
		    bool: True if successful or condition met, False otherwise
		"""
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"Starting isIntCompat.")
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"someValue: {}".format(someValue))
		# Check if a value is an integer or not.
		try:
			int(someValue)
			return True
		except:
			return False

	# calcRgbHexValsFromRgbLevels
	########################################
	def calcRgbHexValsFromRgbLevels(self, valuesDict):
		"""
		Convert red, green, blue integer values from valuesDict to a space-separated hex string.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    str: the result string
		"""
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"Starting calcRgbHexValsFromRgbLevels.")
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"valuesDict: {}".format(valuesDict))
		# Convert RGB integer values to RGB hex values.
		rgbHexVals= list()
		for channel in ['red', 'green', 'blue']:
			fieldValue = 0
			# Make sure the field values are integers.
			if channel in valuesDict and self.isIntCompat(valuesDict[channel]):
				fieldValue = int(valuesDict[channel])
			# Make sure the values are within valid limits.
			if fieldValue < 0:
				fieldValue = 0
			elif fieldValue > 255:
				fieldValue = 255
			# Convert integers to hexadecimal values.
			rgbHexVals.append("%02X" % fieldValue)
		# Return all 3 values as a string separated by a single space.
		return ' '.join(rgbHexVals)

	# calcRgbHexValsFromHsbLevels
	########################################
	def calcRgbHexValsFromHsbLevels(self, valuesDict):
		"""
		Convert hue, saturation, brightness values from valuesDict to a space-separated RGB hex string.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    str: the result string
		"""
		if self.decideMyLog("Loop"):
			self.indiLOG.log(10,"Starting calcRgbHexValsFromHsbLevels.")
			self.indiLOG.log(10,"valuesDict: {}".format(valuesDict))
		# Convert HSB integer values to RGB hex values.
		rgbHexVals= list()
		hue = 0
		saturation = 0
		brightness = 0
		brightnessSource = valuesDict.get('brightnessSource', "custom")
		brightnessDevId = valuesDict.get('brightnessDevice', 0)
		brightnessVarId = valuesDict.get('brightnessVariable', 0)
		# Make sure the values for device and variable IDs are integers to prevent
		#   errors during integer conversion.
		try:    brightnessDevId = int(brightnessDevId)
		except: brightnessDevId = 0
		try:    brightnessVarId = int(brightnessVarId)
		except: brightnessVarId = 0

		for channel in ['hue', 'saturation', 'brightness']:
			fieldValue = 0
			# Make sure the field values are integers.
			if channel in valuesDict and self.isIntCompat(valuesDict[channel]):
				fieldValue = int(valuesDict[channel])
			# Make sure the values are within valid limits.
			if fieldValue < 0:
				fieldValue = 0
			if channel == 'hue':
				if fieldValue > 360:
					fieldValue = 360
				hue = fieldValue
			elif channel == 'saturation':
				if fieldValue > 100:
					fieldValue = 100
				saturation = fieldValue
			elif channel == 'brightness':
				# If the brightnessSource is something other than "custom" get the current
				#   value of the device or variable to which the brightness should be derived.
				if brightnessSource == "variable":
					self.indiLOG.log(20,"brightnessVarId: {}".format(brightnessVarId))
					fieldValue =	 indigo.variables[brightnessVarId].value
					if self.isIntCompat(fieldValue):
						fieldValue = int(fieldValue)
				elif brightnessSource == "dimmer":
					fieldValue = indigo.devices[brightnessDevId].brightness
					if self.isIntCompat(fieldValue):
						fieldValue = int(fieldValue)
				if fieldValue > 100:
					fieldValue = 100
				brightness = fieldValue
		# Convert from HSB to RGB.
		hsb = HSVColor(hue, saturation / 100.0, brightness / 100.0)
		rgb = hsb.convert_to('rgb', rgb_type='wide_gamut_rgb')
		red = int(round(rgb.rgb_r))
		green = int(round(rgb.rgb_g))
		blue = int(round(rgb.rgb_b))
		# Convert integers to hexadecimal value while appending it to the rbgHexVals tuple.
		rgbHexVals.append("%02X" % red)
		rgbHexVals.append("%02X" % green)
		rgbHexVals.append("%02X" % blue)
		# Return all 3 values as a string separated by a single space.
		return ' '.join(rgbHexVals)

	# rgbColorPickerUpdated
	########################################
	def rgbColorPickerUpdated(self, valuesDict, typeId, devId):
		"""
		Convert a color picker hex string to individual RGB and HSB fields in valuesDict.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str): the device or action type identifier string
		    devId (int): the Indigo device ID

		Returns:
		    indigo.Dict: updated valuesDict with computed color values
		"""
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"Starting rgbColorPickerUpdated.")
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"typeId: {}\ndevId: {}\nvaluesDict: {}".format(typeId, devId, valuesDict))
		# Get the raw 3 byte, space-separated hex string from the color picker.
		rgbHexList = valuesDict['rgbColor'].split()
		# Assign the RGB values.
		red = int(rgbHexList[0], 16)
		green = int(rgbHexList[1], 16)
		blue = int(rgbHexList[2], 16)
		# Convert the RGB values to HSL/HSV for use in the HSB actions.
		rgb = RGBColor(red, green, blue, rgb_type='wide_gamut_rgb')
		hsb = rgb.convert_to('hsv')
		hue = int(round(hsb.hsv_h * 1.0))
		saturation = int(round(hsb.hsv_s * 100.0))
		brightness = int(round(hsb.hsv_v * 100.0))

		# Assign the values to the appropriate valuesDict items.
		valuesDict['red'] = red
		valuesDict['green'] = green
		valuesDict['blue'] = blue
		valuesDict['hue'] = hue
		valuesDict['saturation'] = saturation
		valuesDict['brightness'] = brightness

		# Can send a live update to the hardware here:
		#    self.sendSetRGBWCommand(valuesDict, typeId, devId)

		del valuesDict['rgbColor']
		return (valuesDict)

	# rgbColorFieldUpdated
	########################################
	def rgbColorFieldUpdated(self, valuesDict, typeId, devId):
		"""
		Combine individual red/green/blue fields into a single hex color string in valuesDict.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str): the device or action type identifier string
		    devId (int): the Indigo device ID

		Returns:
		    indigo.Dict: updated valuesDict with computed color values
		"""
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"Starting rgbColorFieldUpdated.")
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"typeId: {}\ndevId: {}\nvaluesDict: {}".format(typeId, devId, valuesDict))
		valuesDict['rgbColor'] = self.calcRgbHexValsFromRgbLevels(valuesDict)

		# Can send a live update to the hardware here:
		#    self.sendSetRGBWCommand(valuesDict, typeId, devId)

		del valuesDict['red']
		del valuesDict['green']
		del valuesDict['blue']
		return (valuesDict)

	# hsbColorFieldUpdated
	########################################
	def hsbColorFieldUpdated(self, valuesDict, typeId, devId):
		"""
		Combine individual hue/saturation/brightness fields into a hex color string in valuesDict.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str): the device or action type identifier string
		    devId (int): the Indigo device ID

		Returns:
		    indigo.Dict: updated valuesDict with computed color values
		"""
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"Starting hsbColorFieldUpdated.")
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"typeId: {}\ndevId: {}\nvaluesDict: {}".format(typeId, devId, valuesDict))
		valuesDict['rgbColor'] = self.calcRgbHexValsFromHsbLevels(valuesDict)

		# Can send a live update to the hardware here:
		#    self.sendSetRGBWCommand(valuesDict, typeId, devId)

		del valuesDict['hue']
		del valuesDict['saturation']
		del valuesDict['brightness']
		return (valuesDict)

	# getActionConfigUiValues
	########################################
	def getActionConfigUiValues(self, pluginProps, typeId, devId):
		"""
		Return initial values for the action configuration UI, adding confirmHubNumberText if needed.

		Args:
		    pluginProps (indigo.Dict): the device plugin properties dictionary
		    typeId (str): the device or action type identifier string
		    devId (int): the Indigo device ID

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		valuesDict, errorsDict =  super(Plugin, self).getActionConfigUiValues(pluginProps, typeId, devId)
		if typeId in ['actionEnableDisableSensor']:
			valuesDict['confirmHubNumberText'] = "first select hue bridge and click confirm"
		return (valuesDict, errorsDict)

	# getMenuActionConfigUiValues
	########################################
	def getMenuActionConfigUiValues(self, menuId):
		"""
		Return initial values for menu action configuration UI dialogs.

		Args:
		    menuId (str): the menu item identifier string

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		#self.indiLOG.log(10,"getMenuActionConfigUiValues menuId:{}".format(menuId) )

		valuesDict = indigo.Dict()
		errorMsgDict = indigo.Dict()
		if menuId in ['menuEnableDisableSensor','menuRenameHueDevice','trackSpecificDevice']:
			valuesDict['confirmHubNumberText'] = "first select hue bridge and click confirm"
		return (valuesDict, errorMsgDict)



	# activate scene 
	########################################
	def sceneListGenerator(self, filter="", valuesDict=None, typeId="", targetId=0, verbose=False):
		"""
		Generate a sorted list of V2 API scene IDs and names for scene activation dialogs.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    targetId (int, default 0): the target Indigo device ID for list callbacks
		    verbose (bool, default False): if True, include extra detail in log output

		Returns:
		    list: list of (sceneId, label) tuples for UI scene selection
		"""
		# Used in actions t for scenes activation
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting sceneListGenerator.  filter:{}\n valuesDict: {}, typeId: {}, targetId: {}, hubNumberSelected:{}".format(filter, valuesDict, typeId, targetId, self.hubNumberSelected))

		xList = list()

		hubNumber = self.hubNumberSelected
		hubList = []
		for hubN in self.ipAddresses:
			if not self.isvalidIP(self.ipAddresses[hubN]): continue
			if not self.apiVersion.get(hubN,"") == "2":  continue
			hubList.append(hubN)
			self.hubNumberSelected = hubN

		if self.apiVersion.get(self.hubNumberSelected,"") == "2":
			for hubNumber in hubList:
				if not self.hubIsEnabled[hubNumber]: continue
				services = self.allV2Data[hubNumber]['services']
				devices = self.allV2Data[hubNumber]['devices']
				if "scene" not in services: continue
				for sceneId in services['scene']:
					scene = services['scene'][sceneId]
					if "metadata" in scene:
						if verbose:
							sceneName = scene['metadata']['name']
						else:
							sceneName = " :"+scene['metadata']['name']+": "
	
					else:
						sceneName = " "
					for sctype  in ['group', 'grouped_light']:
						if sctype in scene:
							scData = scene[sctype]
							rid = scData['rid']
							rtype =	scData['rtype']
							service = self.getServiceDict(hubNumber, rtype, rid )
							if service != dict():
								if "metadata" in service:
									addToLights = ""
									if "children" in service:
										for child in service['children']:
											if  child['rtype'] == "device":
												splitName =  self.getDeviceDictItem(hubNumber, child['rid'], 'id_v1')
												if splitName is not None:
													splitName = splitName.split("/")
													if len(splitName) == 3 and splitName[1].find("light") > -1:
														addToLights += splitName[-1]+";"
											elif child['rtype']  == "light":
												splitName = self.getServiceDictItem(hubNumber, child['rtype'], child['rid'], "id_v1" )
												if splitName is not None:
													splitName = splitName.split("/")
													if len(splitName) == 3 and splitName[1].find("light") > -1:
														addToLights += splitName[-1]+";"
	
										if verbose:
											name = "{:30s} {:8s} {:17s} {:}".format(services[rtype][rid]['metadata']['name'], rtype, sceneName, addToLights.strip(";"))
										else:
											name = services[rtype][rid]['metadata']['name']+ " / " +rtype+sceneName + "Li:"+addToLights.strip(";")
										####  ==  Office / zone :bright: group
										#name = rtype+sceneName+services[rtype][rid]['metadata']['name']+" / "+sctype
										xList.append([sceneId, name])
									else:
										if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"sceneListGenerator.  no metadata")
								else:
									if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"sceneListGenerator.  not in services")

		else: # for v1 api
			services = self.allV1Data.get(hubNumber, dict())
			if "scenes" not in services: return [(0,"no scene available")]
			#if self.decideMyLog("EditSetup"): self.indiLOG.log(20,"sceneListGenerator. scenes:{}".format(services['scenes']))
			for sceneId in services['scenes']:
				scene = services['scenes'][sceneId]
				groupId  = scene['group']
				if "groups" in services:
					groups = services['groups']
					if groupId in groups:
						group = groups[groupId]
						name = scene['name'] + " - Grp:"+groupId
						if "lights" in group:
							name += " - Li:"+ (",").join(group['lights'])
						xList.append([sceneId, name])



		return sorted(xList, key = lambda x: x[1])


	########################################
	# List Generation and Support Methods
	########################################
	def getDeviceConfigUiValues(self, pluginProps, typeId="", devId=0):
		"""
		Return initial values for device configuration UI and set the selected hub number.

		Args:
		    pluginProps (indigo.Dict): the device plugin properties dictionary
		    typeId (str, default ""): the device or action type identifier string
		    devId (int, default 0): the Indigo device ID

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		theDictList =  super(Plugin, self).getDeviceConfigUiValues(pluginProps, typeId, devId)
		if "hubNumber" in theDictList[0]:
			self.hubNumberSelected = theDictList[0]['hubNumber']
		else:
			self.hubNumberSelected = ""
		theDictList[0]['confirmHubNumberText'] = "first select hue bridge and click confirm"
		return theDictList


	# Users List Item Selected (callback from action UI)
	########################################
	def usersListItemSelected(self, valuesDict=None, typeId="", deviceId=0):
		"""
		Handle user selection in action dialog by storing the selection and clearing scene fields.

		Args:
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    deviceId (int, default 0): the Indigo device ID

		Returns:
		    indigo.Dict: updated valuesDict
		"""
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"Starting usersListItemSelected.  valuesDict: {}, typeId: {}, targetId: {}".format(valuesDict, typeId, deviceId))

		self.usersListSelection = valuesDict['userId']
		# Clear these dictionary elements so the sceneLights list will be blank if the sceneId is blank.
		valuesDict['sceneLights'] = list()
		valuesDict['sceneId'] = ""

		return valuesDict


	# Scenes List Item Selected (callback from action UI)
	########################################
	def scenesListItemSelected(self, valuesDict=None, typeId="", deviceId=0):
		"""
		Store the selected scene ID when a scene is chosen in an action dialog.

		Args:
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    deviceId (int, default 0): the Indigo device ID

		Returns:
		    indigo.Dict: updated valuesDict
		"""
		if self.decideMyLog("Loop"): self.indiLOG.log(10,"Starting scenesListItemSelected.  valuesDict: {}, typeId: {}, targetId: {}".format(valuesDict, typeId, deviceId))

		self.sceneListSelection = valuesDict['sceneId']

		return valuesDict


	# Groups List Item Selected (callback from action UI)
	########################################
	def groupsListItemSelected(self, valuesDict=None, typeId="", deviceId=0):
		"""
		Store the selected group ID when a group is chosen in an action dialog.

		Args:
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    deviceId (int, default 0): the Indigo device ID

		Returns:
		    indigo.Dict: updated valuesDict
		"""
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting groupsListItemSelected.  valuesDict: {}, typeId: {}, targetId: {}".format(valuesDict, typeId, deviceId))

		self.groupListSelection = valuesDict['groupId']

		return valuesDict


	# Bulb List Generator  not used anymore to be deleted
	########################################
	def bulbListGenerator(self, filter="", valuesDict=None, typeId="", targetId=0):
		"""
		Generate a list of available Hue lights on configured bridges for device configuration UI.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    targetId (int, default 0): the target Indigo device ID for list callbacks

		Returns:
		    list: list of (bulbId, label) tuples for UI bulb selection
		"""
		# Used in actions that need a list of Hue bridge devices.
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting bulbListGenerator.  filter:{}\n valuesDict: {}, typeId: {}, targetId: {}, hubNumberSelected:{}".format(filter, valuesDict, typeId, targetId, self.hubNumberSelected))

		xList = list()
		devType = "lights"
		devIdTypeId = "bulbId"
		hubNumber = "undefined"
		availableButWrongDevtype = ""
		try:
			if "hubNumber" not in valuesDict: return list()


			if self.hubNumberSelected == "":
				hubNumbers = self.ipAddresses
			else:
				hubNumbers = {self.hubNumberSelected:True}


			deviceAction =  valuesDict.get("deviceAction","EditExisting")

			if deviceAction 	in ['Replace_with_new_Hue_device']: 		addToString = "-newHueDev"
			elif deviceAction 	in ['Replace_with_other_Indigo_device']:	addToString = "-replCandidate"
			else:															addToString = ""

			thisDeviceExists = dict()
			addAtEnd = ""
			otherExistingIndigoDevs = dict()
			for devId in self.deviceList:
				dev = self.deviceCopiesFromIndigo[devId]
				props = dev.pluginProps
				if devIdTypeId not in props: continue
				if targetId == devId:
					thisDeviceExists[dev.states.get('bridge',"")+"-"+props[devIdTypeId]] = devId
				elif dev.states.get('bridge',"") in hubNumbers:
					otherExistingIndigoDevs[dev.states.get('bridge',"")+"-"+props[devIdTypeId]] = devId

			if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"bulbListGenerator: deviceAction:{},\n otherExistingIndigoDevs: {},\n thisDeviceExists:{}".format(deviceAction, otherExistingIndigoDevs, thisDeviceExists))
			# loop through devices on hub
			for hubNumber in hubNumbers:
				for memberId, details in sorted(self.allV1Data[hubNumber][devType].items(), key = lambda x: x[1]['name']):
					if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"bulbListGenerator:  testing{}, thisdev:{} other:{}".format(hubNumber+"-"+memberId, hubNumber+"-"+memberId in thisDeviceExists, hubNumber+"-"+memberId in otherExistingIndigoDevs))
					if hubNumber+"-"+memberId in thisDeviceExists:
						if deviceAction == "EditExisting":
							addAtEnd = [memberId, details['name']+'-..'+details['uniqueid'][-10:]+'-current']
						continue

					elif hubNumber+"-"+memberId in otherExistingIndigoDevs:
						if deviceAction in ['EditExisting','Replace_with_new_Hue_device']:
							if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"bulbListGenerator:  skip, thisDeviceExists  already exixts in Indigo,{}-ID:{}".format(hubNumber+"-"+memberId, otherExistingIndigoDevs[hubNumber+"-"+memberId]))
							continue

					else:
						if deviceAction not in ['Replace_with_new_Hue_device']:
							if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"bulbListGenerator:  not a new hue device :{}".format(hubNumber+"-"+memberId))
							continue

					if typeId == "":
						# If no typeId exists, list all devices.
						xList.append([memberId, details['name']])

					elif typeId == "hueBulb" and details['type'] == kHueBulbDeviceIDType:
						xList.append([memberId, '{}-..{}{}'.format(details['name'], details['uniqueid'][-10:], addToString)])

					elif typeId == "hueAmbiance" and details['type'] == kAmbianceDeviceIDType:
						xList.append([memberId, '{}-..{}{}'.format(details['name'], details['uniqueid'][-10:], addToString)])

					elif typeId == "hueLightStrips" and details['type'] == kHueBulbDeviceIDType:
						xList.append([memberId, '{}-..{}{}'.format(details['name'], details['uniqueid'][-10:], addToString)])

					elif typeId == "hueLivingColorsBloom" and details['type'] == kLivingColorsDeviceIDType:
						xList.append([memberId, '{}-..{}{}'.format(details['name'], details['uniqueid'][-10:], addToString)])

					elif typeId == "hueLivingWhites" and details['type'] == kLivingWhitesDeviceIDType:
						xList.append([memberId, '{}-..{}{}'.format(details['name'], details['uniqueid'][-10:], addToString)])

					elif typeId == "hueOnOffDevice" and details['type'][0:len(kOnOffOnlyDeviceIDType)] == kOnOffOnlyDeviceIDType:
						xList.append([memberId, '{}-..{}{}'.format(details['name'], details['uniqueid'][-10:], addToString)])

					elif filter.find('anyLight') > -1:
						xList.append([memberId, '{}-..{}{}'.format(details['name'], details['uniqueid'][-10:], addToString)])

					if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"bulbListGenerator:  xList {}".format(xList))
					availableButWrongDevtype += "name:\"{}\", GW#:{}, id:{}, hue-type:\"{}\" equivalent to indigoDev-type:\"{}\"\n ".format(details['name'],  hubNumber, memberId, details['type'], kmapHueTypeToIndigoDevType.get(details['type'],"") )

			if addAtEnd !="": 	xList.append(addAtEnd)

			# Debug
			if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"bulbListGenerator: Return {} list is {}".format(devType, xList))

		except Exception:
			self.indiLOG.log(30,"Unable to obtain the configuration from the Hue bridge #{}".format(hubNumber), exc_info=True)

		if xList == list():
			self.indiLOG.log(20,"!!! no correntsponding light found, please check your selections !!!\nyour selection was: Bridge# {}, indigo devType:\"{}\"=\"{}\" maps to hue-type:\"{}\"\navailable on the Bridge# {} are:\n{}".format(
								hubNumber, typeId, kmapIndigodevTypeToIndigofulldevType.get(typeId,""),  kmapIndigoDevTypeToHueType.get(typeId,""), hubNumber, availableButWrongDevtype))
			self.printHueData({"whatToPrint":"mappingOfNames","sortBy":""},"")

		return xList


	# Group List Generator listed inaction to be removed 
	########################################
	def groupListGenerator(self, filter="", valuesDict=None, typeId="", targetId=0):
		"""
		Generate a list of available Hue groups for device configuration UI.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    targetId (int, default 0): the target Indigo device ID for list callbacks

		Returns:
		    list: list of (groupId, label) tuples for UI group selection
		"""
		# Used in actions that need a list of Hue bridge groups.
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting groupListGenerator.\n  filter: {}\n  valuesDict: {}\n  typeId: {}\n  targetId: {}" .format(filter, valuesDict, typeId, targetId))

		xList = list()
		devType = "groups"
		devIdTypeId = "groupId"
		try:

			if "hubNumber" in valuesDict:
				hubNumbers = {valuesDict['hubNumber']:True}
			else:
				if self.hubNumberSelected == "":
					hubNumbers = {"0":True}
				else:
					hubNumbers = {self.hubNumberSelected:True}


			currentDev = dict()
			existing = dict()
			addAtEnd = ""
			excludeList = dict()

			for deviceId in copy.copy(self.deviceList):
				if deviceId not in indigo.devices:
					del self.deviceList[deviceId]
					continue
				device = self.deviceCopiesFromIndigo[deviceId]
				props = device.pluginProps
				if devIdTypeId not in props: continue
				if  device.states.get('bridge',"") not in hubNumbers:
					excludeList[device.states.get('bridge',"")+"-"+props[devIdTypeId]] = deviceId
					continue

				if targetId == deviceId:
					currentDev[device.states.get('bridge',"")+"-"+props[devIdTypeId]] = deviceId
				else:
					existing[device.states.get('bridge',"")+"-"+props[devIdTypeId]] = deviceId


			if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"groupListGenerator  bf select existing: {}  excludeList: {}, hubNumbers:{}".format(existing, excludeList, hubNumbers))
			for hubNumber in hubNumbers:
				if hubNumber not in self.allV1Data: continue
				for memberId, details in sorted(self.allV1Data[hubNumber][devType].items(), key = lambda x: int(x[0])):
					if hubNumber+"-"+memberId in excludeList:
						continue
					if hubNumber+"-"+memberId in currentDev:
						addAtEnd = [memberId, "{} -current".format(details['name'])]
					elif hubNumber+"-"+memberId in existing:
						xList.append([memberId, "{} - already an indigo device".format(details['name'])])
					else:
						xList.append([memberId, "{}-{}:{}".format(hubNumber, memberId, details['name'])])

			if currentDev == dict():	xList.append((0,"all"))
			if addAtEnd !="":			xList.append(addAtEnd)
		except Exception:
			self.indiLOG.log(30,"Unable to obtain the configuration from the Hue bridge.{}".format(self.hubNumberSelected), exc_info=True)

	# Debug
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"groupListGenerator: Return {} list is {}".format(devType, xList))

		return xList


	# Bulb Device List Generator
	########################################
	def bulbAndGroupDeviceListGenerator(self, filter="", valuesDict=None, typeId="", targetId=0):
		"""
		Generate a list of all Hue light and group Indigo devices for action dialogs.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    targetId (int, default 0): the target Indigo device ID for list callbacks

		Returns:
		    list: list of (id, label) tuples for UI bulb/group selection
		"""
		# Used in actions that need a list of Hue Lights plugin devices that aren't
		#   attribute controllers or groups.
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting bulbAndGroupDeviceListGenerator.\n  filter: {}\n  valuesDict: {}\n  typeId: {}\n  targetId: {}".format(filter, valuesDict, typeId, targetId))

		xList = list()

		# Iterate over our devices, and return the available devices as a 2-tuple list.
		for deviceId in copy.copy(self.deviceList):
			if deviceId not in indigo.devices:
				del self.deviceList[deviceId]
				continue
			device = self.deviceCopiesFromIndigo[deviceId]
			if device.pluginProps.get('type', "") in ['Extended color light', 'Color light', 'Color temperature light'] or device.deviceTypeId == "hueGroup":
				xList.append([deviceId, device.name])

		# Sort the list.  Use the "lambda" Python inline function to use the 2nd item in the tuple list (device name) as the sorting key.
		xList = sorted(xList, key = lambda x: x[1])
		# Debug
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"bulbAndGroupDeviceListGenerator: Return Hue device list is {}".format(xList))


		return xList


	# Generate Presets List
	########################################
	def presetListGenerator(self, filter="", valuesDict=None, typeId="", deviceId=0):
		"""
		Generate a numbered list of preset memories for use in save/recall preset action dialogs.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    deviceId (int, default 0): the Indigo device ID

		Returns:
		    list: list of (presetId, label) tuples for UI preset selection
		"""
		# Used by action dialogs to generate a list of Presets saved in the Hue Lights plugin prefs.
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting presetListGenerator.\n  filter: {}\n  valuesDict: {}\n  typeId: {}\n  deviceId: {}".format(filter, valuesDict, typeId, deviceId))

		xList = list()	# Menu item list.

		presets = self.pluginPrefs.get('presets', None)
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"presetListGenerator: Presets in plugin prefs:\n{}".format(presets))

		if presets is not None:
			presetNumber = 0

			for preset in presets:
				# Determine whether the Preset has saved data or not.
				hasData = ""
				if len(presets[presetNumber][1]) > 0:
					hasData = "*"

				presetNumber += 1
				presetName = preset[0]
				xList.append((presetNumber,  "{} {}: {}".format(hasData, presetNumber, presetName)))
		else:
			xList.append((0, "-- no presets --"))

		return xList


	# Generate Users List
	########################################
	def usersListGenerator(self, filter="", valuesDict=None, typeId="", deviceId=0):
		"""
		Generate a list of Hue scene creators (bridge users) for action dialogs.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    deviceId (int, default 0): the Indigo device ID

		Returns:
		    list: list of (userId, label) tuples for UI user selection
		"""
		# Used by action dialogs to generate a list of Hue scene "owner" devices or "Creators".
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting usersListGenerator.\n  filter: {}\n  valuesDict: {}\n  typeId: {}\n  deviceId: {}".format(filter, valuesDict, typeId, deviceId))

		xList = list()	# Menu item list.

		# Add a list item at the top for all items.
		xList.append(('all', "All Scene Creators"))

		if "hubNumber" not in valuesDict: return xList
		hubNumber = valuesDict['hubNumber']

		if hubNumber in self.allV1Data:
			if self.allV1Data[hubNumber]['users'] is not None:
				for userId, userData in self.allV1Data[hubNumber]['users'].items():
					userName = userData.get('name', "(unknown)")
					# Hue API convention when registering an application (a.k.a. "user")
					#   is to name the "user" as <app name>#<device name>.  We'll translate that
					#   here to something more readable and descriptive for the list.
					userName = userName.replace("#", " app on ")
					if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"usersListGenerator: usersListSelection value: {}, userId: {}, userData: {}".format(self.usersListSelection, userId, json.dumps(userData, indent=2)))
					# Don't display the "Indigo Hue Lights" user as that's this plugin which
					#   won't have any scenes associated with it, which could be confusing.
					if userName != "Indigo Hue Lights":
						xList.append((userId, hubNumber+"-"+userName))

		return xList


	# Generate Scenes List
	########################################
	def scenesListGenerator(self, filter="", valuesDict=None, typeId="", deviceId=0):
		"""
		Generate a list of Hue scenes filtered by selected scene creator for action dialogs.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    deviceId (int, default 0): the Indigo device ID

		Returns:
		    list: list of (sceneId, label) tuples for UI scene selection
		"""
		# Used by action dialogs to list Hue scenes on the Hue bridge for a particular "owner" device.
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting scenesListGenerator.  filter: {}  valuesDict: {}  typeId: {}  deviceId: {}, self.hubNumberSelected:{}".format(filter, valuesDict, typeId, deviceId, self.hubNumberSelected))

		xList = list()	# Menu item list.

		if "hubNumber" not in valuesDict: return xList
		hubNumber = valuesDict['hubNumber']
		if hubNumber in self.allV1Data:
			if self.allV1Data[hubNumber]['scenes'] is not None:
				for sceneId, sceneData in self.allV1Data[hubNumber]['scenes'].items():
					sceneOwner = sceneData.get('owner', "")
					sceneName = sceneData.get('name', "(unknown)")
					if valuesDict.get('userId', "all") == "all":
						# In rare cases, a scene may not have an owner...
						if sceneOwner == "none" or sceneOwner == "":
							sceneDisplayName = sceneName + " (from an unknown scene creator)"
						else:
							# Make sure the scene owner still exists. In rare cases they may not.
							if sceneOwner in self.allV1Data[hubNumber]['users'] :
								sceneDisplayName = sceneName + " (from " + self.allV1Data[hubNumber]['users'][sceneOwner]['name'].replace("#", " app on ") + ")"
							else:
								sceneDisplayName = sceneName + " (from a removed scene creator)"
					else:
						# Don't add the "(from ... app on ...)" string to the scene name if that Scene Creator was selected.
						sceneDisplayName = sceneName
					sceneLights = sceneData.get('lights', list())
					if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"scenesListGenerator: usersListSelection value: {}, sceneId: {}, sceneOwner: {}, sceneName: {}, sceneData: {}".format(self.usersListSelection, sceneId, sceneOwner, sceneName, json.dumps(sceneData, indent=2)))
					# Filter the list based on which Hue user (scene owner) is selected.
					if sceneOwner == self.usersListSelection or self.usersListSelection == "all" or self.usersListSelection == "":
						xList.append((sceneId, sceneDisplayName))

						# Create a descriptive list of the lights that are part of this scene.
						self.sceneDescriptionDetail = "Lights in this scene:\n"
						i = 0
						for light in sceneLights:
							if i > 0:
								self.sceneDescriptionDetail += ", "
							lightName = self.allV1Data[hubNumber]['lights'][light]['name']
							self.sceneDescriptionDetail += lightName
							i += 1

		return xList



	# Generate Lights List for a Scene
	########################################
	def generateSceneListV2(self, valuesDict=None, typeId="", menuId="", deviceId=0):
		"""
		Generate a sorted list of V2 API scenes from scenesV2 for UI selection.

		Args:
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    menuId (str, default ""): the menu item identifier string
		    deviceId (int, default 0): the Indigo device ID

		Returns:
		    list: list of (sceneId, label) tuples for UI scene selection
		"""
		# Used by action dialogs to generate a list of lights in a Hue scene, limited by Hue group.
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting generateSceneListV2.  valuesDict: {}".format( valuesDict))

		xList = list()	# List item list.
		for sceneId in self.scenesV2:
			try: 
				scene = self.scenesV2[sceneId]
				xList.append((sceneId, scene['name']))
			except: pass
		return sorted(xList, key = lambda x: x[1])



	# generateSmartSceneListV2
	########################################
	def generateSmartSceneListV2(self, valuesDict=None, typeId="", menuId="", deviceId=0):
		"""
		Generate a sorted list of V2 smart scenes from allV2Data for UI selection.

		Labels are formatted as "room_or_zone_name / scene_name".
		Keys are stored as "hubNumber/uuid" for use in recallSmartSceneV2.

		Args:
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    menuId (str, default ""): the menu item identifier string
		    deviceId (int, default 0): the Indigo device ID

		Returns:
		    list: sorted list of (key, label) tuples for UI smart scene selection
		"""
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo, "Starting generateSmartSceneListV2. valuesDict: {}".format(valuesDict))
		xList = []
		for hubNumber in self.allV2Data:
			services = self.allV2Data[hubNumber].get('services', {})
			smartScenes = services.get('smart_scene', {})
			for sceneUuid, scene in smartScenes.items():
				try:
					sceneName = scene.get('metadata', {}).get('name', sceneUuid)
					groupName = ""
					rtype = scene.get('group', {}).get('rtype', "")
					rid   = scene.get('group', {}).get('rid', "")
					if rtype and rid and rtype in services and rid in services[rtype]:
						groupName = services[rtype][rid].get('metadata', {}).get('name', "")
					label = "{} / {}".format(groupName, sceneName) if groupName else sceneName
					xList.append((hubNumber + "/" + sceneUuid, label))
				except Exception:
					pass
		return sorted(xList, key=lambda x: x[1])

	# Generate Lights List for a Scene
	########################################
	def sceneLightsListGenerator(self, filter="", valuesDict=None, typeId="", deviceId=0):
		"""
		Generate a list of lights in the intersection of a given scene and group.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    deviceId (int, default 0): the Indigo device ID

		Returns:
		    list: list of (lightId, label) tuples for the scene
		"""
		# Used by action dialogs to generate a list of lights in a Hue scene, limited by Hue group.
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting sceneLightsListGenerator.\n  filter: {}\n  valuesDict: {}\n  typeId: {}\n  deviceId: {}".format(filter, valuesDict, typeId, deviceId))

		xList = list()	# List item list.

		sceneId = valuesDict.get('sceneId', "")
		groupId = valuesDict.get('groupId', "")

		for hubNumber in self.allV1Data:
			if not self.hubIsEnabled[hubNumber]: continue
			if "scenes" not in self.allV1Data[hubNumber]: continue
			if sceneId == "":
				# The sceneId is blank. This only happens when the action/menu dialog is
				#   called for the first time (or without any settings already saved). This
				#   means that the first item of both scene and group lists will be displayed
				#   in the action/menu dialog, set the sceneId based on that assumption.
				try:
					# We're using "try" here because it's possible there are 0 scenes
					#   on the bridge.  If so, this will throw an exception.
					sceneId = next(iter(self.allV1Data[hubNumber]['scenes']))
					if groupId == "":
						# If the groupId is blank as well (likely), set it to "0" so the
						#   intersectingLights list is populated properly below.
						groupId = "0"
				except Exception:
					# Just leave the sceneId blank.
					pass

			# If the sceneId isn't blank, get the list of lights.
			if sceneId != "" and sceneId in self.allV1Data[hubNumber]['scenes'] :
				# Get the list of lights in the scene.
				sceneLights = self.allV1Data[hubNumber]['scenes'][sceneId]['lights']
				if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"sceneLightsListGenerator: sceneLights value:{}".format(sceneLights))
				# Get the list of lights in the group.
				# If the groupId is 0, then the all lights group was selected.
				if groupId != "0":
					groupLights = self.allV1Data[hubNumber]['groups'][groupId]['lights']
					if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"sceneLightsListGenerator: groupLights value:{}".format(groupLights))
					# Get the intersection of scene lights and group lights.
					intersectingLights = list(set(sceneLights) & set(groupLights))
				else:
					# Since no group limit was selected, all lights in the scene
					#   should appear in the list.
					intersectingLights = sceneLights
				if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"sceneLightsListGenerator: intersectingLights value:{}".format(intersectingLights))

				# Get the name on the Hue bridge for each light.
				for lightId in intersectingLights:
					lightName = self.allV1Data[hubNumber]['lights'][lightId]['name']
					xList.append((lightId, lightName))

		return xList


	# Generate Lights List for a Group
	########################################
	def groupLightsListGenerator(self, filter="", valuesDict=None, typeId="", deviceId=0):
		"""
		Generate a list of light IDs and names belonging to a given Hue group.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    deviceId (int, default 0): the Indigo device ID

		Returns:
		    list: list of (lightId, label) tuples in the group
		"""
		# Used by action dialogs to generate lists of lights in a Hue group.
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting groupLightsListGenerator.\n  filter: {}\n  valuesDict: {}\n  typeId: {}\n  deviceId: {}".format(filter, valuesDict, typeId, deviceId))

		xList = list()	# List item list.
		groupId = ""
		groupLights = dict()
		try:
			groupId = valuesDict.get('groupId', "")

			if self.hubNumberSelected == "":
				return xList
			# If the group ID is not blank, let's try to find the current selection in the valuesDict.
			if groupId != "":
				# Get the list of lights in the group.
				# If the groupId is 0, then the all lights group was selected.
				if groupId == "0":
					groupLights = self.allV1Data[self.hubNumberSelected ]['lights'].keys()
				else:
					if groupId in  self.allV1Data[self.hubNumberSelected ]['groups']:
						groupLights = self.allV1Data[self.hubNumberSelected ]['groups'][groupId]['lights']
				if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"groupLightsListGenerator: groupLights value:{}".format(groupLights))

				# Get the name on the Hue bridge for each light.
				for lightId in groupLights:
					lightName = self.allV1Data[self.hubNumberSelected ]['lights'][lightId]['name']
					xList.append((lightId, lightName))

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
			self.indiLOG.log(40,"hubNumber:{}, groupId:{}, type:{}. ".format(self.hubNumberSelected , groupId, type(groupId)))
		if len(xList) == 0:
			xList.append((-1, "no lights available"))
		return xList


	# Sensor List Generator
	########################################
	def sensorListGenerator(self, filter="", valuesDict=None, typeId="", targetId=0):
		"""
		Generate a filtered list of sensor devices based on type filter for UI dropdowns.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    targetId (int, default 0): the target Indigo device ID for list callbacks

		Returns:
		    list: list of (sensorId, label) tuples for UI sensor selection
		"""
		# Used in actions and device configuration windows that need a list of sensor devices.
		doPrint = False
		if doPrint or self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting sensorListGenerator.\n  filter: {}\n  valuesDict: {}\n  typeId: {}\n  targetId: {}".format(filter, valuesDict, typeId, targetId))

		xList = list()
		addAtEnd= list()
		useFilter = filter.replace(",","")
		
		if doPrint or self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting sensorListGenerator.\n  filter:{}".format(useFilter))

			# Iterate over our sensors, and return a sorted list in Indigo's format
			#   The "lambda" keyword in Python creates an inline function. Here it returns the device name.
		for devId in self.deviceCopiesFromIndigo:
				device = self.deviceCopiesFromIndigo[devId]
				#if device.states["id_v1"].find("sensor") == -1 and device.deviceTypeId not in ksensorsWithNoidV1: continue
				sensorDetails = {'type':device.states.get('type'),'name':device.name}
				sensorId = devId
				#if doPrint or self.decideMyLog("EditSetup"): self.indiLOG.log(20,"sensorListGenerator.  {}".format(device.name))
				if useFilter == "":
					# If no filter exists, list all devices.
					xList.append([sensorId, sensorDetails['name']])

				elif useFilter.find("hueContactSensor") > -1 and device.deviceTypeId  == "hueContactSensor":
					xList.append([sensorId, sensorDetails['name']])

				elif  useFilter.find("hueMotionArea") > -1  and device.deviceTypeId  == "hueMotionArea":
					xList.append([sensorId, sensorDetails['name']])

				elif useFilter.find("hueMotionSensor") > -1 and sensorDetails['type'] == "ZLLPresence":
					xList.append([sensorId, sensorDetails['name']])

				elif useFilter == "hueMotionTemperatureSensor" and sensorDetails['type'] == "ZLLTemperature":
					xList.append([sensorId, sensorDetails['name']])

				elif useFilter == "hueMotionLightSensor" and sensorDetails['type'] == "ZLLLightLevel":
					xList.append([sensorId, sensorDetails['name']])

				elif useFilter == "hueDimmerSwitch" and sensorDetails['type'] == "ZLLSwitch" and sensorDetails['modelid'] in kSwitchDeviceIDs and sensorDetails['modelid'] in kmapSensordevTypeToModelId['hueDimmerSwitch']:
					xList.append([sensorId, "{}".format(sensorDetails['name'])])

				elif useFilter == "hueRotaryWallRing" and sensorDetails['type'] == "ZLLRelativeRotary" and sensorDetails['modelid'] in kSwitchDeviceIDs and sensorDetails['modelid'] in kmapSensordevTypeToModelId['hueRotaryWallRing']:
					xList.append([sensorId, "{}".format(sensorDetails['name'])])

				elif useFilter == "hueRotaryWallSwitches" and sensorDetails['type'] == "ZLLSwitch" and sensorDetails['modelid'] in kSwitchDeviceIDs and sensorDetails['modelid'] in kmapSensordevTypeToModelId['hueRotaryWallSwitches']:
					xList.append([sensorId, "{}".format(sensorDetails['name'])])

				elif useFilter == "hueSmartButton" and sensorDetails['type'] == "ZLLSwitch" and sensorDetails['modelid'] in kSwitchDeviceIDs and sensorDetails['modelid'] in kmapSensordevTypeToModelId['hueSmartButton']:
					xList.append([sensorId, "{}".format(sensorDetails['name'])])

				elif useFilter == "hueWallSwitchModule" and sensorDetails['type'] == "ZLLSwitch" and sensorDetails['modelid'] in kSwitchDeviceIDs and sensorDetails['modelid'] in kmapSensordevTypeToModelId['hueWallSwitchModule']:
					xList.append([sensorId, "{}".format(sensorDetails['name'])])

				elif useFilter == "hueTapSwitch" and sensorDetails['type'] == "ZGPSwitch" and sensorDetails['modelid'] in kSwitchDeviceIDs and sensorDetails['modelid'] in kmapSensordevTypeToModelId['hueTapSwitch']:
					xList.append([sensorId, "{}".format(sensorDetails['name'])])
				# This also shows Niko switches...

				elif useFilter == "runLessWireSwitch" and sensorDetails['type'] == "ZGPSwitch" and sensorDetails['modelid'] in kSwitchDeviceIDs and sensorDetails['modelid'] in kmapSensordevTypeToModelId['runLessWireSwitch']:
					xList.append([sensorId, "{}".format(sensorDetails['name'])])


				elif useFilter.find('noswitch') > -1:
					#self.indiLOG.log(20,"sensorListGenerator.  {}, sensorDetails:{}".format(device.name, sensorDetails))
					if  sensorDetails['type'] is not None and sensorDetails['type'].lower().find('switch') == -1 and sensorDetails['type'].lower().find('rotary') == -1:
						if useFilter.find('oneSensor') > -1  and (sensorDetails['type'] in kSupportedSensorTypes or sensorDetails['type'] == "grouped_motion"):
							xList.append([sensorId, "{}".format(sensorDetails['name'])])


				elif useFilter.find('anySensor') > -1 and (sensorDetails['type'] in kSupportedSensorTypes or sensorDetails['type'] == "grouped_motion"):
					xList.append([sensorId, "{}".format(sensorDetails['name'])])
					addAtEnd = ['*', 'all sensors, use * for new name']

				elif useFilter.find('oneSensor') > -1 and (sensorDetails['type'] in kSupportedSensorTypes or sensorDetails['type'] == "grouped_motion"):
					xList.append([sensorId, "{}".format(sensorDetails['name'])])

		if addAtEnd != list():
			xList.append(addAtEnd)
		xList = sorted(xList, key = lambda x: x[1])
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"sensorListGenerator: Return sensor list is {}".format(xList) )

		return xList


	# Light List Generator
	########################################
	def lightsListGenerator(self, filter="", valuesDict=None, typeId="", targetId=0):
		"""
		Generate a filtered list of light devices for UI dropdowns.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    targetId (int, default 0): the target Indigo device ID for list callbacks

		Returns:
		    list: list of (bulbId, label) tuples for UI light selection
		"""
		# Used in actions and device configuration windows that need a list of sensor devices.
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting lightsListGenerator.\n  filter: {}\n  valuesDict: {}\n  typeId: {}\n  targetId: {}".format(filter, valuesDict, typeId, targetId))

		xList = list()
		useFilter = filter.replace(",","")
		for devId in self.deviceCopiesFromIndigo:
			device = self.deviceCopiesFromIndigo[devId]
			if "id_v1"  not in device.states: continue
			if device.states["id_v1"].find("light") == -1: continue
			lightDetails = {'type':device.states.get('type'),'name':device.name}
			lightId = devId
			if filter.find('oneLight') > -1:
				xList.append([lightId, "{}".format(lightDetails['name'])])
			if filter.find('anyLight') > -1:
				xList.append([lightId, "{}".format(lightDetails['name'])])
				addAtEnd = ['*', 'all lights, use * for new name']
		xList = sorted(xList, key = lambda x: x[1])
		# Debug
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"lightsListGenerator: Return lights list is {}".format(xList) )

		return xList


	# confirm hub number selection
	########################################
	def confirmGWNumber(self, valuesDict, dummy1="", dummy2=""):
		"""
		Store the selected hub number and update the confirmation text in the configuration dialog.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting confirmGWNumber.\n  filter: {}".format(valuesDict) )
		self.hubNumberSelected = valuesDict['hubNumber']
		valuesDict['confirmHubNumberText'] = 'Bridge selected, continue with selections'
		valuesDict['confirmHubNumberTextVisible'] = True
		return valuesDict

	# exec new host id
	########################################
	def execNewKey(self, valuesDict, dummy1="", dummy2=""):
		"""
		Update host ID, IP address, and hub version for the selected bridge and save to preferences.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""

		newkey = valuesDict['newKey']
		oldkey = self.hostIds.get(self.hubNumberSelected,"empty")
		if newkey != "":
			self.hostIds[self.hubNumberSelected] = newkey
			self.pluginPrefs['hostIds'] = json.dumps(self.hostIds)

		newIpNumber = valuesDict['newIpNumber']
		oldIpNumber = self.ipAddresses.get(self.hubNumberSelected,"empty")
		if self.isvalidIP(newIpNumber):
			self.ipAddresses[self.hubNumberSelected] = newIpNumber
			self.pluginPrefs['addresses'] = json.dumps(self.ipAddresses)

		newHubVersion = valuesDict['newHubVersion']
		oldhubVersion = self.hubVersion.get(self.hubNumberSelected,"empty")
		if newHubVersion in ['1','2']:
			self.hubVersion[self.hubNumberSelected] = newHubVersion
			self.pluginPrefs['hubVersion'] = json.dumps(self.hubVersion)


		return valuesDict

	########################################
	##### move device between bridges  #####
	########################################
	# confirm hub number selection for move of device between hubs
	########################################
	def confirmGWNumbers(self, valuesDict, dummy1="", dummy2=""):
		"""
		Confirm two different bridge selections for a device move operation and validate they differ.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""

		self.hubNumberSelectedOld = valuesDict['hubNumberOld']
		self.hubNumberSelectedNew = valuesDict['hubNumberNew']
		if self.hubNumberSelectedNew == self.hubNumberSelectedOld:
			valuesDict['MSG'] = 'must select 2 different bridges'
			self.indiLOG.log(30,"Move DEV.. must select 2 different bridges from >{}< and to >{}< are the same ".format(self.hubNumberSelectedNew, self.hubNumberSelectedOld))
			return valuesDict
		valuesDict['MSG'] = 'Bridge selected, continue with selections'
		#if self.decideMyLog("EditSetup"): self.indiLOG.log(20,"Move DEV.. bridges selected: from:{} to {}".format(self.hubNumberSelectedFrom, self.hubNumberSelectedTo))
		return valuesDict

	# GroupSensLightGeneratorForMove
	########################################
	def GroupSensLightGeneratorForMove(self, filter="", valuesDict=None, typeId="", targetId=0):
		"""
		Generate a sorted list of devices on the old bridge for move operations.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    targetId (int, default 0): the target Indigo device ID for list callbacks

		Returns:
		    list: list of (id, label) tuples for UI move selection
		"""
		# Used in actions and device configuration windows that need a list of sensor devices.
		#if self.decideMyLog("EditSetup"): self.indiLOG.log(20,"Move DEV..  starting lightsListGeneratorForMove.\n  filter: {}\n  valuesDict: {}\n  typeId: {}\n  targetId: {}".format(filter, valuesDict, typeId, targetId))

		xList = list()
		if self.hubNumberSelectedOld == "":
			return [['0','please select Old bridge first']]
		if self.hubNumberSelectedNew == '':
			return [['0','please select New bridge first']]

		fromTo, sensorOrLightOrGroup = filter.split("-")

		for devId in self.deviceCopiesFromIndigo:
			dev = self.deviceCopiesFromIndigo[devId]
			hubN = str(dev.states.get("bridge",""))
			if ( ( fromTo == "old" and hubN == self.hubNumberSelectedOld ) or
				 ( fromTo == "new"   and hubN == self.hubNumberSelectedNew   )  ):
				if  sensorOrLightOrGroup in dev.pluginProps:
					xList.append([dev.id, "{}/{}".format(dev.name, dev.deviceTypeId)])

		xList = sorted(xList, key = lambda x: x[1])
		# Debug
		#if self.decideMyLog("EditSetup"): self.indiLOG.log(20,"Move DEV..  lightsListGeneratorForMove: Return light list is {}".format(xList) )

		return xList

	# moveAllToNewBridgePrintOnly
	########################################
	def moveAllToNewBridgePrintOnly(self, valuesDict, dummy1="", dummy2=""):
		"""
		Call moveAllToNewBridge in print-only mode to preview matches without moving.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    None
		"""
		self.moveAllToNewBridge(valuesDict, printOnly=True)

	# moveAllToNewBridge
	########################################
	def moveAllToNewBridge(self, valuesDict, dummy1="", dummy2="", printOnly=False):
		"""
		Loop through all devices on the old bridge, find name matches on the new bridge, and move or print them.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    printOnly (bool, default False): the printOnly value

		Returns:
		    None
		"""

		# this will loop through old bridge and new bridge
		# will try to find a match in device name on bridge
		# then call  executeMoveToNewBridge to move that device to new bridge
		#
		try:
			self.indiLOG.log(20,"moveAllToNewBridge: .. looping through all devices on bridge#{} and trying to find matches on bridge#{}".format(self.hubNumberSelectedOld, self.hubNumberSelectedNew) )
			noMatch = list()
			matchFound = ""
			types = ['bulbId', 'sensorId', 'groupId']

			# this makes it much faster

			for devId in self.deviceCopiesFromIndigo:
				devOld = self.deviceCopiesFromIndigo[devId]
				propsOld = devOld.pluginProps
				hubNumbnerOld = devOld.states.get('bridge',"")
				if hubNumbnerOld != self.hubNumberSelectedOld: 						continue
				nameOnBridge = devOld.states.get('nameOnBridge','yy')
				moved = False
				devTypeId = "xxx"
				devTypeIdOld = "xxx"
				for devTypeId in types:
					if devTypeId not in propsOld: 									continue
					devTypeIdOld = propsOld[devTypeId]
					break

				for devId2 in self.deviceCopiesFromIndigo:
					devNew = self.deviceCopiesFromIndigo[devId2]
					if devOld.id == devNew.id: 										continue
					propsNew = devNew.pluginProps
					hubNumbnerNew = devNew.states.get('bridge',"")
					if hubNumbnerNew != self.hubNumberSelectedNew: 					continue
					if nameOnBridge != devNew.states.get('nameOnBridge','xx'): 		continue
					if devTypeId not in propsNew: 									continue

					valuesDict[devTypeId+'New'] = devNew.id
					valuesDict[devTypeId+'Old'] = devOld.id
					if printOnly:
						matchFound += "{}{:>3} {:35s} - {:47s} -> {:>3} {:}\n".format(devTypeId[0], devTypeIdOld, nameOnBridge, devNew.name,  propsNew[devTypeId], devOld.name)
						moved = True
						break
					else:
						self.executeMoveToNewBridge(valuesDict, devTypeId)
						moved = True
						break


				if not moved:
					noMatch.append("{}{:>3} {:35s} - {}".format(devTypeId[0],devTypeIdOld, nameOnBridge, devOld.name))
			noMatch = "\n".join(sorted(noMatch))
			self.indiLOG.log(20,"moveAllToNewBridge: .. If there are found matches: !!! there can be acidental matches with same name on bridge.  change those first before actually moving !!!")
			self.indiLOG.log(20,"moveAllToNewBridge: ..    found matches for ... \n ID name on bridge --------------------  - indigo name----------------------------------       ID indigo Name on new Bridge \n{} END OF MATCHES ======================".format(matchFound) )
			self.indiLOG.log(20,"moveAllToNewBridge: .. No matches  found on new bridge for  ...\n  ID name on bridge -------------------- - indigo name on old bridge ----------------------------------\n{}".format(noMatch) )
		except Exception:
			self.indiLOG.log(30,"", exc_info=True)


	# now execute the move
	########################################
	def executeMoveGroupToNewBridge(self, valuesDict, dummy1="", dummy2=""):
		"""
		Move a group device from old bridge to new bridge by calling executeMoveToNewBridge.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		return self.executeMoveToNewBridge(valuesDict, "groupId")

	# executeMoveSensorToNewBridge
	########################################
	def executeMoveSensorToNewBridge(self, valuesDict, dummy1="", dummy2=""):
		"""
		Move a sensor device from old bridge to new bridge by calling executeMoveToNewBridge.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		return self.executeMoveToNewBridge(valuesDict, "sensorId")

	# executeMoveLightToNewBridge
	########################################
	def executeMoveLightToNewBridge(self, valuesDict, dummy1="", dummy2=""):
		"""
		Move a light device from old bridge to new bridge by calling executeMoveToNewBridge.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		return self.executeMoveToNewBridge(valuesDict, "bulbId")


	# now execute the move
	########################################
	def executeMoveToNewBridge(self, valuesDict, devType):
		"""
		Transfer all states and properties from a new-bridge device to an old-bridge device and delete the new device.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    devType (str): the Hue device type category string (e.g. 'lights', 'sensors')

		Returns:
		    None
		"""
		# this will move a device from an old bridge to a new bridge
		#
		try:
			self.indiLOG.log(20,"Move DEV..  Starting ExecuteMoveToNewBridge: {}".format(valuesDict) )
			if self.hubNumberSelectedOld == "":
				valuesDict['MSG'] = "ERROR: select old bridge"
				self.indiLOG.log(30,"Move DEV..  ERROR:  bridge Old is not selected" )
				return valuesDict
			if self.hubNumberSelectedNew == "":
				valuesDict['MSG'] = "ERROR: select new bridge"
				self.indiLOG.log(30,"Move DEV..  ERROR:  bridge New is not selected" )
				return valuesDict
			newID = devType+"New"
			oldID = devType+"Old"
			theIDNew = int(valuesDict[newID]) # these the bub sensor group ids
			theIdOld = int(valuesDict[oldID])

			try: devOld = indigo.devices[theIdOld]
			except:
				valuesDict['MSG'] = "ERROR: Old dev not in indigo"
				if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Move DEV..  Old dev does not exist in indigo > {} <".format(theIdOld ) )
				return valuesDict

			try: devNew= indigo.devices[theIDNew]
			except:
				valuesDict['MSG'] = "ERROR: New dev not in indigo"
				self.indiLOG.log(20,"Move DEV..  New does not exist in indigo > {} <".format(theIDNew ) )
				return valuesDict

			propsOld = devOld.pluginProps
			propsNew = devNew.pluginProps
			oldBridgeDevNumber = str(propsOld.get(devType, ""))	# capture before props are overwritten below

			if devOld.deviceTypeId != devNew.deviceTypeId:
				self.indiLOG.log(30,"Move DEV..  Old >{}<  tNew  >{}<  have differnt devType ids: {} != {}".format(devOld.name, devNew.name,  devOld.deviceTypeId , devNew.deviceTypeId) )
				valuesDict['MSG'] = "ERROR: differnt dev types"
				return valuesDict

			self.indiLOG.log(20,"Move DEV:{}  to  {}".format(devNew.name, devOld.name ) )
			for state in devNew.states:
				if state not in devOld.states:
					self.indiLOG.log(20,"Move  state>{}< not in >old< , skipping".format(state) )
					continue
				self.indiLOG.log(20,"Move DEV: moving state: {} value >{}< overwriting state value: >{}<".format( state, devNew.states[state], devOld.states[state]) )
				self.updateDeviceState(devOld, state, devNew.states[state])


			for prop in propsNew:
				self.indiLOG.log(20,"Move DEV:  moving prop: {} value >{}< overwriting old prop ".format(prop, propsNew[prop]) )
				propsOld[prop] = propsNew[prop]
			del self.deviceList[devNew.id]

			devidReplaced = False
			for hueDeviceId in self.allV2Data[self.hubNumberSelectedNew]['devices']:
				if 'indigoId' in self.allV2Data[self.hubNumberSelectedNew]['devices'][hueDeviceId]:
					if self.allV2Data[self.hubNumberSelectedNew]['devices'][hueDeviceId]['indigoId']  == theIDNew:
						self.allV2Data[self.hubNumberSelectedNew]['devices'][hueDeviceId]['indigoId'] = devOld.id
						if theIDNew in  self.deviceList:
							self.deviceList[theIdOld] = copy.copy(self.deviceList[theIDNew])
							del self.deviceList[theIDNew]
						devidReplaced = True
	
			for service in self.allV2Data[self.hubNumberSelectedNew]['services']:
				for resourceid in self.allV2Data[self.hubNumberSelectedNew]['services'][service]:
					if 'indigoId' in self.allV2Data[self.hubNumberSelectedNew]['services'][service][resourceid]:
						if self.allV2Data[self.hubNumberSelectedNew]['services'][service][resourceid]['indigoId']  == theIDNew:
							self.allV2Data[self.hubNumberSelectedNew]['services'][service][resourceid]['indigoId'] = devOld.id
		
			devOld.replacePluginPropsOnServer(propsOld)
			devOld.name += "-new-"+datetime.datetime.now().strftime("%H:%M:%S")
			devOld.replaceOnServer()

			devtypeName = {"bulbId": "lights", "sensorId": "sensors", "groupId": "groups"}.get(devType, devType[:-2]+"s")	# must match the keys the autocreate checks use
			if self.hubNumberSelectedOld not in self.ignoreMovedDevice:
				self.ignoreMovedDevice[self.hubNumberSelectedOld] = dict()
			if devtypeName not in self.ignoreMovedDevice[self.hubNumberSelectedOld]:
				self.ignoreMovedDevice[self.hubNumberSelectedOld][devtypeName] = dict()

			# keyed by the bridge-side device number (string), which is what the autocreate checks look up
			self.ignoreMovedDevice[self.hubNumberSelectedOld][devtypeName][oldBridgeDevNumber] = time.time()
			devOld = indigo.devices[theIdOld]
			indigo.device.delete(devNew.id)
			self.deviceCopiesFromIndigo[devOld.id] = self.getIndigoDevice(devOld.id, calledFrom="executeMoveToNewBridge")

			for serviceId in self.serviceidToIndigoId:
				indigoidtest = self.serviceidToIndigoId[serviceId]
				if indigoidtest == devNew.id:
					self.serviceidToIndigoId[serviceId] = devOld.id


			self.indiLOG.log(20,"Move DEV..  Bridge/Dev/type: \"{}/{}/{}\" has properties from newly created hue device, new indigo dev:\"{}/{}/{}\" is deleted, devId:{} was replaced".format(self.hubNumberSelectedOld, devOld.name, devOld.deviceTypeId, self.hubNumberSelectedNew, devNew.name, devNew.deviceTypeId, devidReplaced ) )
			valuesDict['MSG'] = "device moved"
			self.deviceStartComm(devOld)

			self.lastTimeHTTPGet[self.hubNumberSelectedNew]['all'] = 10 # force a refresh read from hue hubs and sync w indigo
			self.lastTimeFor['checkMissing'] = 10


		except Exception:
			self.indiLOG.log(30,"", exc_info=True)

		return valuesDict





	########################################
	# Device Update Methods
	########################################

	# Build id_v1 reverse-lookup index
	########################################
	def _buildId_v1Index(self):
		"""
		Rebuild the id_v1 → indigoId reverse-lookup index from the current device cache.

		Scans all cached devices and maps each device's 'id_v1' state to its Indigo
		device ID, keyed by hubNumber.  Call this after a full bridge poll or after
		any bulk device creation so that digestV2Event can do O(1) lookups instead
		of an O(n) linear scan per event.

		Args:
		    None

		Returns:
		    None
		"""
		idx = {str(xx): {} for xx in range(kHueBridges)}
		for dId, dev in dict.items(self.deviceCopiesFromIndigo):
			v1 = dev.states.get('id_v1', '')
			if v1:
				hub = dev.pluginProps.get('hubNumber', '0')
				idx.setdefault(hub, {})[v1] = dId
		self._id_v1Index = idx

	# Mark Device Dirty
	########################################
	def markDirty(self, devId: int) -> None:
		"""
		Mark a cached Indigo device as dirty so the next read triggers a fresh fetch.

		Args:
		    devId (int): the Indigo device ID to mark as needing a cache refresh

		Returns:
		    None
		"""
		self.deviceCopiesFromIndigo.mark_dirty(devId)

	# ---- device icon helpers -------------------------------------------------
	########################################
	def _resolveIconStyle(self, device):
		"""Icon style for this device: its own iconStyle prop, or the plugin-wide default when 'standard'."""
		style = device.pluginProps.get('iconStyle', 'standard')
		if style == 'standard':
			style = getattr(self, 'iconStyle', 'default')
		return style

	def _iconFor(self, device, sel):
		"""Remap an on/off state-image selector to the device's icon style.
		'default' (by type): return the caller's already type-appropriate selector unchanged.
		'greenOnRedOff'/'redOnGreenOff': map on->green / off->red (SensorOn/SensorTripped), swapped per polarity.
		Colour styles apply only to on/off devices; sensors keep their native icon (a motion sensor is
		already grey=no-motion / red=motion, which is meaningful and must not be recoloured). Non on/off
		selectors (e.g. TemperatureSensor) are left unchanged."""
		try:
			if sel is None: return None
			style = self._resolveIconStyle(device)
			if style not in ('greenOnRedOff', 'redOnGreenOff'):
				return sel
			# sensors keep their native (motion/contact/temperature/light) icon regardless of colour style
			if device.deviceTypeId in ("hueMotionSensor","hueMotionArea","hueGroupedMotion","hueContactSensor",
										"hueMotionTemperatureSensor","hueMotionLightSensor"):
				return sel
			K = indigo.kStateImageSel
			onSels  = (K.DimmerOn,  K.PowerOn,  K.MotionSensorTripped, K.LightSensorOn, K.SensorOn)
			offSels = (K.DimmerOff, K.PowerOff, K.MotionSensor,        K.LightSensor,   K.SensorOff)
			if   sel in onSels:  isOn = True
			elif sel in offSels: isOn = False
			else: return sel
			# SensorOn renders green; SensorOff renders GREY (not red), so use SensorTripped for red.
			green, red = K.SensorOn, K.SensorTripped
			if style == 'greenOnRedOff':
				return green if isOn else red
			return red if isOn else green
		except Exception:
			return sel

	def _defaultIconFor(self, device):
		"""Type-default on/off state image at the device's current onState (used by the one-time migration).
		Returns None for types with no meaningful on/off icon (bridge, button remotes) so they are left as-is."""
		try:
			tid = device.deviceTypeId
			try:    isOn = bool(device.onState)
			except Exception: isOn = False
			K = indigo.kStateImageSel
			if tid in ("hueBulb","hueAmbiance","hueLightStrips","hueLivingColorsBloom","hueLivingWhites","hueGroup"):
				return K.DimmerOn if isOn else K.DimmerOff
			# on/off plug and switch/button remotes -> on/off icon (buttons may have no real onState -> off)
			if tid in ("hueOnOffDevice","hueWallSwitchModule","runLessWireSwitch","hueTapSwitch",
					   "hueDimmerSwitch","hueSmartButton","hueRotaryWallSwitches","hueRotaryWallRing",
					   "hueAttributeController"):
				return K.PowerOn if isOn else K.PowerOff
			if tid in ("hueMotionSensor","hueMotionArea","hueGroupedMotion","hueContactSensor"):
				return K.MotionSensorTripped if isOn else K.MotionSensor
			if tid == "hueMotionTemperatureSensor":
				return K.TemperatureSensor
			if tid == "hueMotionLightSensor":
				return K.LightSensorOn if isOn else K.LightSensor
			return None
		except Exception:
			return None

	def applyDeviceIconsNow(self):
		"""Plugins-menu action: (re)apply the icon to every plugin device now, per its current state and
		its configured icon style (plugin default or per-device override). Lets the user apply the icon
		setting on demand instead of relying on the one-time, version-gated startup migration."""
		n = 0; skipped = 0
		for device in indigo.devices.iter(self.pluginId):
			try:
				sel = self._defaultIconFor(device)	# type-default on/off for the current state
				if sel is None:
					# types with no on/off icon (button remotes, bridge) — nothing meaningful to set
					skipped += 1
					continue
				device.updateStateImageOnServer(self._iconFor(device, sel))	# remap per style (default = unchanged)
				n += 1
			except Exception:
				pass
		self.indiLOG.log(20, "applyDeviceIconsNow: set icons on {} device(s); {} skipped (no on/off icon, e.g. buttons/bridge)".format(n, skipped))
		return

	# Update Device State
	########################################
	def updateDeviceState(self, device, state, value=None, decimalPlaces=None, uiValue=None, uiImage=None, calledFrom="", log=False):
		"""
		Update one or more Indigo device states on the server only if the new values differ from current.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    state (str): the Indigo device state key name to update
		    value (any, default None): the value to set for the device state
		    decimalPlaces (int, default None): number of decimal places for numeric state display
		    uiValue (str, default None): the human-readable UI string for the state value
		    uiImage (str, default None): the Indigo UI image constant for the state icon
		    calledFrom (str, default ""): caller label used in log messages for tracing
		    log (bool, default False): if True, log the state update to the plugin log

		Returns:
		    None
		"""
		# Change the device state or states on the server
		#   if it's different than the current state.
		try:
		
			# Note that the uiImage value, if passed, should be a valid
			# Indigo State Image Select Enumeration value as defined at
			# http://wiki.indigodomo.com/doku.php?id=indigo_7_documentation:device_class.
			logChanges = log or  (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', False))
			if self.trackSpecificDevice == device.id:	sendLog = 20
			else: 										sendLog = self.sendDeviceUpdatesTo
			logChanges = logChanges or self.decideMyLog("UpdateIndigoDevices")
			if logChanges: self.indiLOG.log(sendLog,"updateDeviceState: dev:{},  ====================== calledFrom:{}".format(device.name, calledFrom  )	)		# Create a temporary key/value list to be used for device updating.


			# First determine if we've been sent a key/value list or a device object.
			if state.__class__ == list:
				tempKeyValList= list()
				topLevelUiImage = uiImage   # preserve the kwarg before the loop clobbers the name
				# Loop through the key/value items in the list.
				for statesDict in state:
					# Make sure the minimum required dictionary items exist.
					if "key" not in statesDict:
						self.doErrorLog("updateDeviceState: One of the key/value dicts passed in a multi-state update request is missing the \"key\" item. Unable to update any states for the \"{}\" device. State update:{}.".format(device.name, statesDict), key="stateUpd-noKey-"+str(device.name))
						return

					if  "value" not in statesDict:
						self.doErrorLog("updateDeviceState: One of the key/value dicts passed in a multi-state update request is missing the \"value\" item. Unable to update any states for the \"{}\" device. State update:{}.".format(device.name, statesDict), key="stateUpd-noValue-"+str(device.name))
						return

					sKey = statesDict['key']

					# Get any optional dictionary items that may have been passed.

					# First, if the state doesn't even exist on the device, force a reload
					#   of the device configuration to try to add the new state.
					if sKey not in device.states:
						if logChanges: self.indiLOG.log(sendLog,"The \"{}\" device doesn't have the \"{}\" state.  Updating device.".format(device.name , sKey))
						device.stateListOrDisplayStateIdChanged()
						continue

					# Now update the state if the new value (rounded if needed) is different.
					if statesDict['value'] is None:
						continue

					if statesDict['value'] == device.states.get(sKey, None):
						continue
					try:
						if logChanges: self.indiLOG.log(sendLog,"updateDeviceState: Updating device \"{}\" state: {}. Old value = {}. New value = {}".format(device.name, sKey, device.states.get(sKey, ""), statesDict['value']))
					except Exception:
						self.indiLOG.log(30,"updateDeviceState: Updating device \"{}\" state: Unable to display state".format( device.name), exc_info=True)

					# Remove uiImage from the dict unconditionally — it is never a valid Indigo state key.
					# Apply it immediately if set; this fires per-state before the batch update.
					perDictUiImage = statesDict.pop('uiImage', None)
					if perDictUiImage is not None:
						device.updateStateImageOnServer(self._iconFor(device, perDictUiImage))
					if statesDict.get("decimalPlaces","abc") is None:
						del statesDict['decimalPlaces']
					# Keep id_v1 reverse-lookup index in sync.
					if sKey == 'id_v1':
						hub = device.pluginProps.get('hubNumber', '0')
						self._id_v1Index.setdefault(hub, {})[statesDict['value']] = device.id
					# Add the statesDict dictionary to the temporary key/value list to be updated in the device.
					tempKeyValList.append(statesDict)

				# End loop through state key/value list.
				# Update all the states that have changed on the device at one time.
				if logChanges: self.indiLOG.log(sendLog,"updateDeviceState: Updating device \"{}\"  valueList = {}".format(device.name, tempKeyValList))

				device.updateStatesOnServer(tempKeyValList)
				# Apply the top-level uiImage kwarg (passed directly to this method, not via a dict).
				if topLevelUiImage is not None:
					device.updateStateImageOnServer(self._iconFor(device, topLevelUiImage))
				self.markDirty(device.id)   # derived states (e.g. onOffState) updated lazily on next read

			# If state wasn't a list, treat it like a string and just update 1 device state.
			else:
				# Make sure the newValue variable wasn't left blank when passed to this method.
				if value is None:
					self.doErrorLog("updateDeviceState: A None value was passed as the new \"{}\" state for the \"{}\" device. The state value was not changed. Please report this error to the plugin developer. calledFrom:{}".format(state, device.name, calledFrom))
					return

				# First, if the state doesn't even exist on the device, force a reload
				#   of the device configuration to try to add the new state.
				if state not in device.states:
					if logChanges: self.indiLOG.log(sendLog,"The {} device doesn't have the \"{}\" state.  Updating device.".format(device.name , state))
					device.stateListOrDisplayStateIdChanged()
					return

				# Now update the state if the new value (rounded if needed) is different.
				if value != device.states.get(state, None):
					try:
						if logChanges: self.indiLOG.log(sendLog,"updateDeviceState: Updating device \"{}\" state: \"{}\". Old value = {}. New value = {}".format(device.name , state, device.states.get(state, ""), value))
					except Exception:
						self.indiLOG.log(30,"updateDeviceState: Updating device \"{}\" state: Unable to display state".format( device.name), exc_info=True)

					# Actually update the device state now.
					device.updateStateOnServer(state, value, uiValue=uiValue)
					# Keep id_v1 reverse-lookup index in sync.
					if state == 'id_v1':
						hub = device.pluginProps.get('hubNumber', '0')
						self._id_v1Index.setdefault(hub, {})[value] = device.id
					# Update the device UI icon if one was specified.
					if uiImage is not None:
						device.updateStateImageOnServer(self._iconFor(device, uiImage))
				self.markDirty(device.id)   # derived states (e.g. onOffState) updated lazily on next read

			# End if state is a list or not.
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

		return


	# execute the update of all states of each device
	########################################
	def excecStatesUpdate(self, force=False):
		"""
		Apply all batched state updates from updateList to Indigo devices if the refresh interval has elapsed.

		Args:
		    force (bool, default False): if True, bypass timing throttles and force the operation

		Returns:
		    None
		"""
		if not force:
			if time.time() - self.lastTimeFor['stateUpdate'] < self.deltaRefresh['stateUpdate']: return
		self.lastTimeFor['stateUpdate'] = time.time()

		temp = copy.copy(self.updateList)
		self.updateList = dict()
		for devId in temp:
			self.deviceCopiesFromIndigo[devId].updateStatesOnServer(temp[devId])
			self.markDirty(devId)   # derived states (e.g. onOffState) updated lazily on next read
			#self.indiLOG.log(10," devid:{} chlist:{}".format(devId,self.updateList[devId] ))
		return
	# execute the update of all states of each device
	########################################
	def checkIfUpdateState(self, device, key, value, decimalPlaces=None, uiValue=None, uiImage=None, stateUpdateList=None, log=False, calledFrom=""):
		"""
		Append a state update dict to stateUpdateList or call updateDeviceState if the value has changed.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    key (str): the device state key name to check
		    value (any): the value to set for the device state
		    decimalPlaces (int, default None): number of decimal places for numeric state display
		    uiValue (str, default None): the human-readable UI string for the state value
		    uiImage (str, default None): the Indigo UI image constant for the state icon
		    stateUpdateList (list, default None): accumulated list of state update dicts for batch update
		    log (bool, default False): if True, log the state update to the plugin log
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""

		if log: self.indiLOG.log(20,"checkIfUpdateState  dev:{} key:{}, value:{},  cf:{}".format(device.name , key, value, calledFrom))
		if key in device.states:

			if key == "batteryLevel":
				self.setlastBatteryReplaced(device, value)
				
			if uiValue is None: uiValue = ""
			if str(device.states[key]) != str(value):
				if stateUpdateList is not None:
					if decimalPlaces is None:
						apd = {"key":key, "value":value, "uiValue":uiValue, "uiImage":uiImage}
					else:
						apd = {"key":key, "value":value, "uiValue":uiValue, "decimalPlaces":decimalPlaces, "uiImage":uiImage}
					stateUpdateList.append(apd)
					if key == 'brightnessLevel' and 'lastBrightness' in device.states:
						try:
							if int(value) > 0:		# remember the last ON brightness (%), used by 'restore last'
								stateUpdateList.append({"key": "lastBrightness", "value": int(value)})
						except (ValueError, TypeError):
							pass
					if 'lumen' in device.states:
						try:
							lumenMax = int(device.pluginProps.get('lumenMax', 600))
							if key == 'brightnessLevel':
								lumen = int(int(value) * lumenMax / 100 + 0.5)
								stateUpdateList.append({"key": "lumen", "value": lumen, "uiValue": str(lumen)})
							elif key == 'onOffState':
								if not value:
									lumen = 0
								else:
									lumen = int(int(device.states.get('brightnessLevel', 0)) * lumenMax / 100 + 0.5)
								stateUpdateList.append({"key": "lumen", "value": lumen, "uiValue": str(lumen)})
						except (ValueError, TypeError):
							pass
					# numeric sensor value -> fill the derived min/max/average and change/trend states.
					# derived keys are not in K_MINMAX_ALLKEYS, so the recursion ends after one level
					if key in K_MINMAX_ALLKEYS:
						stateUpdateList = self._fillMinMaxAndChanges(device, key, value, stateUpdateList)
					return stateUpdateList
				self.updateDeviceState(device, key, value, uiValue=uiValue, decimalPlaces=decimalPlaces, uiImage=uiImage, calledFrom="checkIfUpdateState")
				if key == 'brightnessLevel' and 'lastBrightness' in device.states:
					try:
						if int(value) > 0:		# remember the last ON brightness (%), used by 'restore last'
							self.updateDeviceState(device, "lastBrightness", int(value))
					except (ValueError, TypeError):
						pass
				if 'lumen' in device.states:
					try:
						lumenMax = int(device.pluginProps.get('lumenMax', 600))
						if key == 'brightnessLevel':
							lumen = int(int(value) * lumenMax / 100 + 0.5)
							self.updateDeviceState(device, 'lumen', lumen)
						elif key == 'onOffState':
							if not value:
								lumen = 0
							else:
								lumen = int(int(device.states.get('brightnessLevel', 0)) * lumenMax / 100 + 0.5)
							self.updateDeviceState(device, 'lumen', lumen)
					except (ValueError, TypeError):
						pass
				if key in K_MINMAX_ALLKEYS:
					self._fillMinMaxAndChanges(device, key, value, None)
		return stateUpdateList


	# Device ConfigUI - inject the min/max/average + change/trend checkboxes for tracked sensor types
	########################################
	def getDeviceConfigUiXml(self, typeId, devId):
		"""Append the per-state min/max/average and change/trend option fields to the ConfigUI
		of the tracked sensor device types (before </ConfigUI>)."""
		xmlIn = super(Plugin, self).getDeviceConfigUiXml(typeId, devId)
		try:
			# indigo 2026 hands the xml over as bytes (ElementTree.tostring w encoding UTF-8): work on text, return the same type
			isBytes = isinstance(xmlIn, bytes)
			xml = xmlIn.decode("utf-8") if isBytes else xmlIn
			if xml and "</ConfigUI>" in xml and typeId in K_MINMAX_TRACKED and 'id="minMaxEnable_' not in xml:
				xml = xml.replace("</ConfigUI>", _minMaxConfigFieldsXml(typeId) + "</ConfigUI>", 1)
				return xml.encode("utf-8") if isBytes else xml
		except	Exception as e:
			if "{}".format(e).find("None") == -1: self.indiLOG.log(40,"", exc_info=True)
		return xmlIn


	####----------------- min/max/average + changes/trend tracking (same scheme as homematic/piBeacon/uniFiAP plugins) ---------
	def _fillMinMaxAndChanges(self, device, key, value, stateUpdateList):
		"""Dispatch one new sensor reading into the two optional tracking groups of its device."""
		try:
			if key not in K_MINMAX_TRACKED.get(device.deviceTypeId, ()): return stateUpdateList
			try:	val = float(value)
			except:	return stateUpdateList
			props = device.pluginProps
			if props.get("minMaxEnable_"+key, False):
				stateUpdateList = self.fillMinMaxSensors(device, key, val, 1, stateUpdateList)
			if props.get("enableChanges_"+key, False):
				stateUpdateList = self.updateChangedValuesInLastXXMinutes(device, key, val, 1, stateUpdateList)
		except	Exception as e:
			if "{}".format(e).find("None") == -1: self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList

	####-----------------	 ---------
	def fillMinMaxSensors(self, device, stateName, value, decimalPlaces, stateUpdateList):
		"""Raise MaxToday / lower MinToday (with timestamps) and recompute the TIME-WEIGHTED daily average."""
		try:
			if stateName+"_MaxToday" not in device.states:											return stateUpdateList
			if device.pluginProps.get("ignoreZerominMaxEnable_"+stateName, False) and value == 0:	return stateUpdateList
			tNow = datetime.datetime.now().strftime("%H:%M:%S")

			if value > float(device.states[stateName+"_MaxToday"]) or len("{}".format(device.states[stateName+"_MaxTodayAt"])) == 0:
				stateUpdateList = self.checkIfUpdateState(device, stateName+"_MaxToday",   round(value, decimalPlaces), stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, stateName+"_MaxTodayAt", tNow, stateUpdateList=stateUpdateList)

			if (
					( value < float(device.states[stateName+"_MinToday"]) or len("{}".format(device.states[stateName+"_MinTodayAt"])) == 0 ) or
					( value > 0 and device.pluginProps.get("ignoreZerominMaxEnable_"+stateName, False) and float(device.states[stateName+"_MinToday"]) == 0 )
				):
				stateUpdateList = self.checkIfUpdateState(device, stateName+"_MinToday",   round(value, decimalPlaces), stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, stateName+"_MinTodayAt", tNow, stateUpdateList=stateUpdateList)

			if stateName+"_AveToday" in device.states and stateName+"_MeasurementsToday" in device.states:
				devId = device.id
				if devId not in self.averagesCounts: self.averagesCounts[devId] = dict()
				if stateName+"_MeasurementsToday" not in self.averagesCounts[devId]:
					self.averagesCounts[devId][stateName+"_MeasurementsToday"] = [device.states[stateName+"_MeasurementsToday"], 0]
				nMeas = max(0, self.averagesCounts[devId][stateName+"_MeasurementsToday"][0])

				# TIME-WEIGHTED average: a reading is weighted by how LONG it was valid, not by how
				# often it arrived. accumulator = [timeOfLastReading, valueValidSinceThen, secondsSoFarToday],
				# kept in self.changedValues so it is persisted+restored with the change history
				devIdS = "{}".format(devId)
				if devIdS not in self.changedValues: self.changedValues[devIdS] = dict()
				accKey = stateName+"_aveTimeWeighted"
				acc    = self.changedValues[devIdS].get(accKey,"")
				now    = time.time()
				try:	currentAve = float(device.states[stateName+"_AveToday"])
				except:	currentAve = None

				if type(acc) != type([]) or len(acc) != 3:	# first reading, or accumulator lost in a crash
					if currentAve is None or nMeas < 1:		# no usable average yet -> start from this reading
						self.changedValues[devIdS][accKey] = [now, value, 0.]
						newAve = value
					else:
						# AveToday already covers today up to now, so it must KEEP that weight -
						# rebuild the weight from the clock: seconds since midnight
						secsToday = now - time.mktime(datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timetuple())
						self.changedValues[devIdS][accKey] = [now, value, max(0., secsToday)]
						newAve = currentAve
				else:
					lastTime, lastVal, accSecs = acc
					dtSecs = max(0., now - lastTime)		# clock moved backwards -> 0
					if currentAve is None: currentAve = lastVal
					if accSecs + dtSecs > 0:	newAve = (currentAve*accSecs + lastVal*dtSecs) / (accSecs + dtSecs)
					else:						newAve = value
					self.changedValues[devIdS][accKey] = [now, value, accSecs + dtSecs]

				stateUpdateList = self.checkIfUpdateState(device, stateName+"_AveToday", round(newAve, decimalPlaces), stateUpdateList=stateUpdateList)
				self.averagesCounts[devId][stateName+"_MeasurementsToday"][0] += 1
				if time.time() - self.averagesCounts[devId][stateName+"_MeasurementsToday"][1] > 63.1:
					self.averagesCounts[devId][stateName+"_MeasurementsToday"][1] = time.time()
					stateUpdateList = self.checkIfUpdateState(device, stateName+"_MeasurementsToday", nMeas+1, stateUpdateList=stateUpdateList)

		except	Exception as e:
			if "{}".format(e).find("None") == -1: self.indiLOG.log(40,"{} {} {}".format(device.name, stateName, value), exc_info=True)
		return stateUpdateList

	####-----------------	 ---------
	def updateChangedValuesInLastXXMinutes(self, device, stateToUpdate, value, decimalPlaces, stateUpdateList):
		"""Update the <state>_ChangeXX states from the kept history and derive the Trend from it."""
		try:
			if stateToUpdate+"_ChangeHours01" not in device.states: return stateUpdateList

			devIdS = "{}".format(device.id)
			props = device.pluginProps
			trendTimeDeltaMin = int(props.get("trendTimeDeltaMin_"+stateToUpdate,"600"))
			trendDelta = float(props.get("trendDelta_"+stateToUpdate,100.)) / 100.

			updateList = list()
			for suf, code in K_CHANGES_SUFFIXES:
				state = stateToUpdate + suf
				if state not in device.states: continue
				if   suf.find("_ChangeHours")   == 0: deltaSecs = int(suf.split("_ChangeHours")[1])   * 3600
				elif suf.find("_ChangeMinutes") == 0: deltaSecs = int(suf.split("_ChangeMinutes")[1]) * 60
				else: continue
				updateList.append({"state":state, "deltaSecs":deltaSecs, "pointer":0})
			if len(updateList) < 1: return stateUpdateList

			if devIdS not in self.changedValues: self.changedValues[devIdS] = dict()
			if stateToUpdate+"list" in self.changedValues[devIdS]:
				valueList = self.changedValues[devIdS][stateToUpdate+"list"]
			else:
				valueList = [(0,0),(0,0)]

			valueList.append([int(time.time()), round(value, decimalPlaces)])

			updateList = sorted(updateList, key = lambda x: x["deltaSecs"])
			cutMax	= updateList[-1]["deltaSecs"]
			for ii in range(len(valueList)):
				if len(valueList) <= 2: break
				if (valueList[-1][0] - valueList[0][0]) > cutMax: valueList.pop(0)
				else: break

			ll = len(valueList)
			if ll > 1:
				for kk in range(len(updateList)):
					cut = updateList[kk]["deltaSecs"]
					updateList[kk]["pointer"] = 0
					if cut != cutMax:
						for ii in range(ll-1,-1,-1):
							if (valueList[-1][0] - valueList[ii][0]) <= cut:
								updateList[kk]["pointer"] = ii
							else:
								break

					changed = round(( valueList[-1][1] - valueList[updateList[kk]["pointer"]][1] ), decimalPlaces)
					if changed != device.states[updateList[kk]["state"]]:
						stateUpdateList = self.checkIfUpdateState(device, updateList[kk]["state"], changed, stateUpdateList=stateUpdateList)

					if stateToUpdate+"_Trend" in device.states:
						if cut == trendTimeDeltaMin:
							changedPerc = 200 * ( valueList[-1][1] - valueList[updateList[kk]["pointer"]][1] ) / max(0.01, valueList[-1][1] + valueList[updateList[kk]["pointer"]][1] )
							if   changedPerc > trendDelta*8:	Trend = "^^^^"
							elif changedPerc > trendDelta*4:	Trend = "^^^"
							elif changedPerc > trendDelta*2:	Trend = "^^"
							elif changedPerc > trendDelta: 		Trend = "^"
							elif changedPerc < -trendDelta*8:	Trend = "vvvv"
							elif changedPerc < -trendDelta*4:	Trend = "vvv"
							elif changedPerc < -trendDelta*2:	Trend = "vv"
							elif changedPerc < -trendDelta:		Trend = "v"
							else:								Trend = "=="
							if Trend != device.states[stateToUpdate+"_Trend"]:
								stateUpdateList = self.checkIfUpdateState(device, stateToUpdate+"_Trend", Trend, stateUpdateList=stateUpdateList)

			self.changedValues[devIdS][stateToUpdate+"list"] = valueList

		except	Exception as e:
			if "{}".format(e).find("None") == -1: self.indiLOG.log(40,"{} {} {}".format(device.name, stateToUpdate, value), exc_info=True)
		return stateUpdateList

	####-----------------	 ---------
	def moveAveragesToLastDay(self):
		"""At midnight roll the Today min/max/ave/measurement states into Yesterday and reseed Today."""
		try:
			dNow = datetime.datetime.now()
			if dNow.hour != 0 or self.pluginPrefs.get("dayResetMinMax", -1) == dNow.day: return
			self.pluginPrefs["dayResetMinMax"] = dNow.day
			tNow = dNow.strftime("%H:%M:%S")
			self.averagesCounts = dict()
			for device in indigo.devices.iter(self.pluginId):
				if not device.enabled: continue
				if device.deviceTypeId not in K_MINMAX_TRACKED: continue
				stateUpdateList = list()
				for ttx in K_MINMAX_TRACKED[device.deviceTypeId]:
					try:
						if ttx not in device.states or ttx+"_MaxToday" not in device.states: continue
						val = device.states[ttx]
						for xx in ["_Max", "_Min", "_Ave", "_Measurements"]:
							stateUpdateList.append({"key":ttx+xx+"Yesterday", "value":device.states[ttx+xx+"Today"]})
							if xx != "_Measurements": stateUpdateList.append({"key":ttx+xx+"Today", "value":val})
						stateUpdateList.append({"key":ttx+"_MeasurementsToday", "value":1})
						stateUpdateList.append({"key":ttx+"_MaxYesterdayAt", "value":device.states[ttx+"_MaxTodayAt"]})
						stateUpdateList.append({"key":ttx+"_MinYesterdayAt", "value":device.states[ttx+"_MinTodayAt"]})
						stateUpdateList.append({"key":ttx+"_MaxTodayAt", "value":tNow})
						stateUpdateList.append({"key":ttx+"_MinTodayAt", "value":tNow})
						# drop the time-weight accumulator, the new day starts with 0 seconds
						try:	del self.changedValues["{}".format(device.id)][ttx+"_aveTimeWeighted"]
						except: pass
					except	Exception as e:
						if "{}".format(e).find("None") == -1: self.indiLOG.log(40,"", exc_info=True)
				if stateUpdateList:
					try:	device.updateStatesOnServer(stateUpdateList)
					except	Exception as e:
						if "{}".format(e).find("None") == -1: self.indiLOG.log(40,"", exc_info=True)
			self.saveChangedValues(force=True)
		except	Exception as e:
			if "{}".format(e).find("None") == -1: self.indiLOG.log(40,"", exc_info=True)

	####-----------------	 ---------
	def saveChangedValues(self, force=False):
		"""Persist the change history + time-weight accumulators every 10 minutes (restored at startup)."""
		try:
			if not force and time.time() - self.changedValuesSaveLast < 600: return
			self.changedValuesSaveLast = time.time()
			if self.changedValues == dict(): return
			f = open(self.indigoPreferencesPluginDir+"changedValues.json", "w")
			f.write(json.dumps(self.changedValues, sort_keys=True))
			f.close()
		except	Exception as e:
			if "{}".format(e).find("None") == -1: self.indiLOG.log(40,"", exc_info=True)


	# Update Device Properties
	########################################
	def updateDeviceProps(self, device, newProps):
		"""
		Replace device plugin properties on server only if they differ from current properties.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    newProps (dict): new plugin properties dict to apply to the device

		Returns:
		    None
		"""
		# Change the properties on the server only if there's actually been a change.
		if device.pluginProps != newProps:
			if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,"updateDeviceProps: Updating device {} properties.".format(device.name))
			device.replacePluginPropsOnServer(newProps)

		return


	# Rebuild Device
	########################################
	def rebuildDevice(self, device, vd=None):
		"""
		Validate and update device plugin properties to match current capabilities based on device type.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    vd (dict, default None): optional valuesDict passed to validateRGBWhiteOnOffetc

		Returns:
		    None
		"""
		if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,"Starting rebuildDevice.")

		anyChange = False
		props = device.pluginProps
		if "hubNumber" in props: 
			if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,"Checking if the {} device needs to be rebuilt.".format(device.name))
			if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,"Device details before rebuild check:\n{}".format(device))
			hubNumber = props.get('hubNumber', "0")
			if hubNumber == "-1":
				if vd is not None:
					hubNumber = vd.get('hubNumber', "-1")
					if hubNumber == "-1":
						self.indiLOG.log(20,"Device {} is new has no props yet, skipping rebuildDevice".format(device.name))
						return # this is at creation point, props not filled yet
					else:
						props = copy.copy(vd)
	
			if hubNumber not in self.ipAddresses or not self.isvalidIP(self.ipAddresses[hubNumber]):
				self.doErrorLog("bridge number {} not registered in ip-addresses {}, please try to re-pair bridge in config  device causing this:{}".format(hubNumber, self.ipAddresses, device.name), level=30)
				return
	
			newProps = self.validateRGBWhiteOnOffetc(props, deviceTypeId=device.deviceTypeId, devId=device.id, devName=device.name)
	
			if newProps != device.pluginProps:
				if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,"Device properties have changed. New properties:\n{}".format(newProps))
				if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,"Replacing properties on server.")
				device.replacePluginPropsOnServer(newProps)
				anyChange = True
	
			if "created" not in device.states or len(device.states['created']) < 20:
				self.updateDeviceState(device, 'created', datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S") )
	
			if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,"Telling server to reload state list and display state.")
			
		device.stateListOrDisplayStateIdChanged()
		if anyChange:
			self.deviceCopiesFromIndigo[device.id] = self.getIndigoDevice(device.id, calledFrom="rebuildDevice")

		if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,"rebuildDevice complete.")

		return


	# Get ip number and hub id
	########################################
	def getIdsFromDevice(self, device):
		"""
		Return hubNumber, ipAddress, hostId, and paired status from a device's bridge state.

		Args:
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    tuple: (str hueDeviceId, str deviceType) for the given device
		"""
		hubNumber = device.states.get('bridge', "0")
		if (hubNumber not in self.ipAddresses or
			hubNumber not in self.hostIds or
			hubNumber not in self.paired):
			self.doErrorLog("bridge#:{} not properly setup, please check config".format(hubNumber), level=30, key="notSetup-"+str(hubNumber))
			return hubNumber, "","", False
		return hubNumber, self.ipAddresses[hubNumber], self.hostIds[hubNumber], self.paired[hubNumber]




	########################################
	# CHECK for missing
	########################################
	def checkIfcleanUpIndigoTables(self):
		"""
		Call cleanUpIndigoTables if the cleanup interval has elapsed.

		Returns:
		    None
		"""
		if time.time() - self.lastTimeFor['cleanUpIndigoTables'] < self.deltaRefresh['cleanUpIndigoTables']: return
		self.lastTimeFor['cleanUpIndigoTables'] = time.time()
		self.cleanUpIndigoTables()

	# checkIfBridgeUpdates
	########################################
	def checkIfBridgeUpdates(self):
		"""
		Create Indigo bridge devices for each configured bridge if they don't exist, and update their states.

		Returns:
		    None
		"""
		if time.time() - self.lastTimeFor['checkIfBridgeUpdates'] < self.deltaRefresh['checkIfBridgeUpdates']: return
		self.lastTimeFor['checkIfBridgeUpdates'] = time.time()
		
		try:
			bridgeFound = dict()
			for deviceId in self.deviceCopiesFromIndigo:
				device = self.deviceCopiesFromIndigo[deviceId]
				if device.deviceTypeId != "HueBridge": continue
				hubNumber = str(device.states['bridge'])
				if hubNumber not in self.ipAddresses: continue
				bridgeFound[hubNumber] = deviceId
				if self.isvalidIP(self.ipAddresses[hubNumber]):
					stateUpdateList = list()
	
			for hubNumber in self.ipAddresses:
				if not self.isvalidIP(self.ipAddresses[hubNumber]): continue
				if not self.hubIsEnabled[hubNumber]: continue
				if hubNumber in bridgeFound: continue
				name = "Hue_Bridge_"+hubNumber+"_"+self.ipAddresses[hubNumber]
				try: 
					indigo.devices[name]
					continue
				except: pass
				props = dict()
				props['SupportsSensorValue'] = False
				props['SupportsOnState'] = True
				props['SupportsStatusRequest'] = False
				try:
					dev = indigo.device.create(		# bridge
						protocol		= indigo.kProtocol.Plugin,
						address			= "",
						name			= name,
						description		= "created by bridge scan",
						pluginId		= self.pluginId,
						deviceTypeId	= "HueBridge",
						folder			= self.hueFolderID,
						props			= props
						)
					self.updateDeviceState(dev, [
						{'key': 'bridge', 'value': hubNumber},
						{'key': 'created', 'value': datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
					])
					dev = indigo.devices[dev.id]
					self.deviceCopiesFromIndigo[dev.id] = self.getIndigoDevice(dev.id, calledFrom="checkIfBridgeUpdates")
					bridgeFound[hubNumber] = dev.id
					self.indiLOG.log(20,"bridge #: {}  device created: {}.".format( hubNumber, dev.name))
				except Exception:
					self.indiLOG.log(40,"", exc_info=True)
					
			#self.indiLOG.log(30," bridgeFound:{}".format( bridgeFound))
					
			for hubNumber in bridgeFound:
					devId =  bridgeFound[hubNumber]
					device = self.deviceCopiesFromIndigo[devId]
					#self.indiLOG.log(30,"n:{}, devName:{}".format(hubNumber, device.name))
					
					stateUpdateList		= []
					stateUpdateList 	= self.checkIfUpdateState(device, 'enabled', 					self.hubIsEnabled[hubNumber], 	stateUpdateList=stateUpdateList )

					if not self.hubIsEnabled[hubNumber]: 
						self.updateDeviceState(device, stateUpdateList, calledFrom="checkIfBridgeUpdates")
						device.setErrorStateOnServer("disabled")
						continue

					if hubNumber not in self.ipAddresses: 
						indigo.devices.delete(device.id)
						del self.deviceCopiesFromIndigo[device.id]
						continue


					stateUpdateList 	= self.checkIfUpdateState(device, 'bridgeType', 				self.hubVersion[hubNumber], 	stateUpdateList=stateUpdateList )
					stateUpdateList 	= self.checkIfUpdateState(device, 'ipAddress', 					self.ipAddresses[hubNumber], 	stateUpdateList=stateUpdateList )
					stateUpdateList 	= self.checkIfUpdateState(device, 'paired', 					self.paired[hubNumber], 		stateUpdateList=stateUpdateList )
					online = self.testBridgeUp(self.ipAddresses[hubNumber]) == 0
					if not online:	
							device.setErrorStateOnServer("disconnected")
							stateUpdateList 	= self.checkIfUpdateState(device, 'onOffState', 		online, uiValue="offline",		stateUpdateList=stateUpdateList )
					else:			
							stateUpdateList 	= self.checkIfUpdateState(device, 'onOffState', 		online, uiValue="online",		stateUpdateList=stateUpdateList )
							device.setErrorStateOnServer(None)

					allDataV1 = self.allV1Data.get(hubNumber,dict())
					allDataV2 = self.allV2Data.get(hubNumber,dict())
					if self.apiVersion[hubNumber] == "2" and "services" in allDataV2:
						allDevices = allDataV2['devices']
						services = allDataV2['services']
						if "bridge" not in services: continue
						
						for dd in  services['bridge']:
							bridgeOwnerId = services['bridge'][dd]['owner']['rid']
							break

						bridgeDevice = allDevices[bridgeOwnerId]
						product_data = bridgeDevice['product_data']
						
						metadata = bridgeDevice['metadata']
						zigbeeid = bridgeDevice['services']['zigbee_connectivity'][0]
						zigbeeInfo = services['zigbee_connectivity'][zigbeeid]
						if "channel" not in zigbeeInfo: continue

						Hue_dimmer_switch 		= 0
						Hue_smart_button 		= 0
						Hue_tap_dial_switch 	= 0
						Works_with_Hue_Switch 	= 0
						Hue_wall_switch			= 0
						sensorOther				= 0
						Hue_motion_sensor 		= 0
						buttonDevs 				= 0
						swupdates 				= 0
						Extended = 0
						Dimmable = 0
						ColorL = 0
						ColorT = 0
						onOff = 0
						otherL = 0 

						for nn in services.get('button', {}):
							button = services['button'][nn]
							if button.get('buttonNumber',0) == 1:
								buttonDevs += 1	

						for nn in services.get('device_software_update', {}):
							upd = services['device_software_update'][nn]
							if upd.get('state',"") != "no_update":
								swupdates += 1	

						for uuid in allDevices:
							dev = allDevices[uuid]
							if "product_data" not in dev: continue
							product_data = dev['product_data']
							if "product_name" not in product_data: continue
							
							if "light" in dev['services']: 
								tt = product_data.get('HueDeviceType','other').lower()
								if   tt == "extended color light": 		Extended += 1
								elif tt == "dimmable light": 			Dimmable += 1
								elif tt == "color temperature light": 	ColorT += 1
								elif tt == "color light": 				ColorL += 1
								elif tt.find("on/off") > -1:			onOff += 1
								else:						 			
																		otherL += 1
																		self.indiLOG.log(20,"V2 other light type: {}, product_data:{}".format(tt, product_data))

							else:
								tt = product_data['product_name'].lower()
								if   tt.find("dimmer switch") > -1: 			Hue_dimmer_switch += 1
								elif tt.find("smart button") > -1: 				Hue_smart_button += 1
								elif tt.find("tap dial switch") > -1: 			Hue_tap_dial_switch += 1
								elif tt.find("works with") > -1: 				Works_with_Hue_Switch += 1
								elif tt.find("motion sensor") > -1: 			Hue_motion_sensor += 1
								elif tt.find("wall switch module") > -1: 		Hue_wall_switch += 1
								elif tt.find("temp") > -1: 						pass
								elif tt.find("contact") > -1:					pass
								elif tt.find("light") > -1:						pass
								elif tt.find("outdoor") > -1:					pass
								elif tt.find("bridge") > -1: 					pass
								else : 															
																				sensorOther += 1
																				self.indiLOG.log(20,"V2 other sensor type: {}".format(product_data['product_name']))

						
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_extendedColor',		Extended, 								stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_dimmable',			Dimmable, 								stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_colorTemperature',	ColorT, 								stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_color',				ColorL, 								stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_onOff',				onOff, 									stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_other',				otherL, 								stateUpdateList=stateUpdateList )

						# the bridge's OWN product_data (not the loop variable product_data, which is left over
						# from the device-counting loop above and holds the last device, e.g. a motion sensor).
						# Prefer the copy captured during detection (same clip/v2 device resource).
						bridgeProduct = bridgeDevice.get('product_data', {})
						stateUpdateList 	= self.checkIfUpdateState(device, 'hostId', 						self.hostIds[hubNumber],					stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'apiVersion', 					self.apiVersion[hubNumber],					stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'modelId', 						bridgeProduct.get('model_id', ''),			stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'ownerId', 						bridgeOwnerId, 								stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'bridgeVersion', 					bridgeProduct.get('product_archetype', ''),	stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'softwareVersion', 				bridgeProduct.get('software_version', ''),	stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'nameOnBridge', 					metadata['name'],					 		stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'mac', 							zigbeeInfo['mac_address'],	 				stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'zigbeeChannel', 					zigbeeInfo['channel']['value'].split("_")[1], stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_softwareUpdates', 		swupdates, 									stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_dimmer',		Hue_dimmer_switch, 							stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_wall',			Hue_wall_switch, 							stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_SmartButton',	Hue_smart_button, 							stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_TapDial',		Hue_tap_dial_switch,						stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_FriendsOfHue',	Works_with_Hue_Switch, 						stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches', 				buttonDevs, 								stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_other', 		sensorOther, 								stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_totalButtons',	len(services.get('button', {})),					stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_sensor_motion',			Hue_motion_sensor, 							stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_behaviorScripts',		len(services.get('behavior_script', {})), 			stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_securityAreaMotion', 	len(services.get('security_area_motion', {})), 		stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_groupedMotions',		len(services.get('grouped_motion', {})), 			stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights', 				len(services.get('light', {})), 					stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_rooms', 				len(services.get('room', {})), 						stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_zones', 				len(services.get('zone', {})), 						stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_scenes', 				len(services.get('scene', {})), 					stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_sensor_groupedMotion',	len(services.get('grouped_motion', {})),			stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_sensor_areaMotion',		len(services.get('motion_area_configuration', {})),	stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_sensor_contact',		len(services.get('contact', {})),					stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_smartScenes', 			len(services.get('smart_scene', {})), 				stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'hostId', 						self.hostIds[hubNumber],					stateUpdateList=stateUpdateList )

					if "config" in allDataV1:
						
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_resourcelinks', 		len(allDataV1['resourcelinks']), 			stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_rules', 				len(allDataV1['rules']), 					stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_users', 				len(allDataV1['users']), 					stateUpdateList=stateUpdateList )
						stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_schedules', 			len(allDataV1['schedules']), 				stateUpdateList=stateUpdateList )

						if self.apiVersion[hubNumber] == "1":		# for apiv2 we have that above

							Extended = 0
							Dimmable = 0
							ColorL = 0
							ColorT = 0
							onOff = 0
							otherL = 0 
							lights =  allDataV1['lights']
							for uuid in lights:
								dev = lights[uuid]
								if "type" not in dev: continue
								tt = dev['type'].lower()
								if   tt == "extended color light": 		Extended += 1
								elif tt == "dimmable light": 			Dimmable += 1
								elif tt == "color temperature light": 	ColorT += 1
								elif tt == "color light": 				ColorL += 1
								elif tt.find("on/off") > -1:			onOff += 1
								else:						 			
																		otherL += 1
																		self.indiLOG.log(20,"other light type: {}".format(tt))
								
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_extendedColor',		Extended, 	stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_dimmable',			Dimmable, 	stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_colorTemperature',	ColorT, 	stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_color',				ColorL, 	stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_onOff',				onOff, 		stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights_other',				otherL, 	stateUpdateList=stateUpdateList )


							sensors =  allDataV1['sensors']
							bridgeDevice =  allDataV1['config']
							buttonDevs 				= 0
							sensorN 				= 0
							rooms 					= 0
							zones 					= 0
							swupdates 				= 0
							Hue_dimmer_switch		= 0
							Hue_smart_button 		= 0
							Hue_tap_dial_switch 	= 0
							Works_with_Hue_Switch 	= 0
							Hue_wall_switch			= 0
							Hue_motion_sensor 		= 0
							sensorOther				= 0
							
							for uuid in sensors:
								dev = sensors[uuid]
								if "productname" not in dev: continue
								dType = dev['type'].lower()
								if dType.find('rotary') == -1:
									tt = dev['productname'].lower()
									if   tt.find("dimmer switch") > -1: 			Hue_dimmer_switch += 1
									elif tt.find("smart button") > -1: 				Hue_smart_button += 1
									elif tt.find("tap dial switch") > -1: 			Hue_tap_dial_switch += 1
									elif tt.find("works with") > -1: 				Works_with_Hue_Switch += 1
									elif tt.find("motion sensor") > -1: 			Hue_motion_sensor += 1
									elif tt.find("wall switch module") > -1: 		Hue_wall_switch += 1
									elif tt.find("temp") > -1: 						pass
									elif tt.find("light") > -1:						pass
									elif tt.find("outdoor") > -1:					pass
									else : 															
																					sensorOther += 1
																					self.indiLOG.log(20,"v1 other sensor type: {}".format(tt))
								
								if dType in kbuttonTypes:							buttonDevs += 1
								if "swupdate" in dev:
									if dev['swupdate'].get('state') != "noupdates":	swupdates +=1
								
							for uuid in allDataV1['lights']:
								sens = allDataV1['lights'][uuid]
								if "swupdate" in sens:
									if sens['swupdate'].get('state') != "noupdates": swupdates +=1
								
							for uuid in allDataV1['groups']:
								sens = allDataV1['groups'][uuid]
								if sens['type'] == "Room": 							rooms += 1
								if sens['type'] == "Zone": 							zones += 1

							# v1 /api/config fields (raw build number for softwareVersion, e.g. 1978418030)
							stateUpdateList 	= self.checkIfUpdateState(device, 'hostId', 					self.hostIds[hubNumber],			stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'apiVersion', 				bridgeDevice['apiversion'],			stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'modelId', 					bridgeDevice.get('modelid', ''),	stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'ownerId', 					bridgeDevice['bridgeid'], 			stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'bridgeVersion', 				"2",								stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'softwareVersion', 			bridgeDevice['swversion'],			stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'nameOnBridge', 				bridgeDevice['name'],				stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'mac', 						bridgeDevice['mac'], 				stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'zigbeeChannel', 				str(bridgeDevice['zigbeechannel']), stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_lights', 			len(allDataV1['lights']), 			stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_scenes', 			len(allDataV1['scenes']), 			stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_softwareUpdates', 	swupdates, 							stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches', 			buttonDevs, 						stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_rooms', 			rooms, 								stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_zones', 			zones, 								stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_dimmer',		Hue_dimmer_switch, 				stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_SmartButton',	Hue_smart_button, 				stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_TapDial',		Hue_tap_dial_switch, 			stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_FriendsOfHue',	Works_with_Hue_Switch, 			stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_wall',			Hue_wall_switch, 				stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_switches_other', 		sensorOther, 					stateUpdateList=stateUpdateList )
							stateUpdateList 	= self.checkIfUpdateState(device, 'numberOf_sensor_motion',			Hue_motion_sensor, 				stateUpdateList=stateUpdateList )

					
						
					self.updateDeviceState(device, stateUpdateList, calledFrom="checkIfBridgeUpdates")

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

		return 

	# testBridgeUp
	########################################
	def testBridgeUp(self, ipN):
		"""
		Reachability check for a Hue bridge IP, pure Python — a short TCP connect to its https (443) then
		http (80) port. A bridge always listens on one of those, so this is more reliable than ICMP (which
		some networks block) and much cheaper than forking /sbin/ping (no subprocess, negligible CPU).

		Args:
		    ipN (str): the IP address to test

		Returns:
		    int: 0 if reachable, 1 if not (same contract as the old ping-based version)
		"""
		try:
			for port in (443, 80):
				s = None
				try:
					s = socket.create_connection((ipN, port), timeout=0.5)
					return 0
				except Exception:
					continue
				finally:
					if s is not None:
						try:	s.close()
						except Exception:	pass
		except Exception as e:
			if "{}".format(e).find("None") == -1: self.indiLOG.log(40,"", exc_info=True)
		return 1


	# check for non existing devices on Hue bridge
	########################################
	def checkMissing(self):
		"""
		Check if devices in deviceList still exist on the Hue bridge and mark missing ones as deleted.

		Returns:
		    None
		"""

		if self.decideMyLog("Starting"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting checkMissing.")
		if time.time() - self.lastTimeFor['checkMissing'] < self.deltaRefresh['checkMissing']: return
		self.lastTimeFor['checkMissing'] = time.time()
		try:
			for devid in copy.copy(self.deviceList):
				deviceId = int(devid)
				if deviceId not in indigo.devices:
					del self.deviceList[deviceId]
					continue

				anychange = False
				if  time.time() - self.missingOnHubs.get(deviceId,time.time() - self.deltaRefresh['checkMissing'])	< self.deltaRefresh['checkMissing']*8: continue# only check every so often~  600*12 secs (1 hour)
				device = self.deviceCopiesFromIndigo[deviceId]
				pluginProps = device.pluginProps
				hubNumber = device.states.get('bridge',"")

				if self.deviceList[deviceId].get('typeId',-1) in kSensorTypeList:
					if device.deviceTypeId in kSensorTypeList:
						if "sensors" in self.allV1Data[hubNumber]:
							if device.pluginProps['sensorId'] not in self.allV1Data[hubNumber]['sensors']:
								self.indiLOG.log(30,"checkMissing: set state to deleted, device not defined on bridge  dev>{:40s}< type:{}, devlisttype:{}".format(device.name, device.deviceTypeId, self.deviceList[deviceId]  ))
								self.updateDeviceState(device, 'online', False)
								device.setErrorStateOnServer("deleted")
								self.missingOnHubs[deviceId] = time.time()
								anychange = True
				elif self.deviceList[deviceId].get('typeId','') in kLightDeviceTypeIDs:
					if device.deviceTypeId in kLightDeviceTypeIDs:
						if "lights" in self.allV1Data[hubNumber]:
							if device.pluginProps['bulbId'] not in self.allV1Data[hubNumber]['lights']:
								self.indiLOG.log(30,"checkMissing: set state to deleted, device not defined on bridge  dev>{:40s}< type:{}, devlisttype:{}".format(device.name, device.deviceTypeId, self.deviceList[deviceId]  ))
								self.updateDeviceState(device, 'online', False)
								device.setErrorStateOnServer("deleted")
								self.missingOnHubs[deviceId] = time.time()
								anychange = True

				elif self.deviceList[deviceId].get('typeId','') in kGroupDeviceTypeIDs:
					if "groups" in self.allV1Data[hubNumber]:
						if pluginProps['groupId'] not in self.allV1Data[hubNumber]['groups']:
								self.indiLOG.log(30,"checkMissing: set state to deleted, device not defined on bridge  dev>{:40s}< type:{}, devlisttype:{}".format(device.name, device.deviceTypeId, self.deviceList[deviceId]  ))
								self.updateDeviceState(device, 'online', False)
								device.setErrorStateOnServer("deleted")
								self.missingOnHubs[deviceId] = time.time()
								anychange = True
				if anychange:	# per device — refresh the cache copy of the device that actually changed
					self.deviceCopiesFromIndigo[deviceId] = self.getIndigoDevice(deviceId, calledFrom="checkMissing")
					self.saveFileTime = ['checkMissing any change', time.time() + 2]
			self.autocreateV2Devices(calledFrom="checkMissing")

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return
	########################################
	# CHECK for missing  END
	########################################





	########################################
	# Hue Communication Methods
	########################################

	# Get Bulb Status
	########################################
	def getBulbStatus(self, deviceId, verbose = False):
		"""
		Fetch current status of a bulb from the Hue bridge via HTTP GET and update Indigo device states.

		Args:
		    deviceId (int): the Indigo device ID
		    verbose (bool, default False): if True, include extra detail in log output

		Returns:
		    None
		"""
		# Get device status.

		device = self.deviceCopiesFromIndigo[deviceId]


		theId, theType = self.getDeviceIdAndType(device)
		if theId is None: return  

		if theType == 'hueAttributeController':
			# this is not a physical bulb
			return

		hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
		if not paired: return
		if self.apiVersion.get(hubNumber,"1") == "2": return
		if verbose: self.indiLOG.log(20,"Get device status for {}".format(device.name))
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Get device status for {}".format(device.name))
		# Proceed based on the device type.
		if theType == "hueGroup":
			# This is a Hue Group device. Redirect the call to the group status update.
			self.getGroupStatus(deviceId)
			return
		else:

			retCode, bulb, errorsDict =  self.commandToHub_HTTP( hubNumber, "lights/{}".format(theId))
			if not retCode:
				return

		### Parse Data
		#
		# Sanity check the returned data first.
		try:
			# If the bulb variable is a list, then there were processing errors.
			errorDict = bulb[0]
			self.doErrorLog("Error retrieving Hue bulb device status: >>{}<< for device :{}".format(errorDict['error']['description'], device.name))
			return
		except KeyError:
			errorDict= list()
			# If there was a KeyError, then there were no processing errors.

		# Call the method to update the Indigo device with the Hue device info.
		self.allV1Data[hubNumber]['lights'][theId] = bulb
		if verbose: self.indiLOG.log(10,"commandToHub_HTTP {} return {}".format(device.name, bulb))
		self.parseOneHueLightDataV1(bulb, device, hubNumber)

		return



	# Get Group Status
	########################################
	def calculateGroupColor(self, deviceId):
		"""
		Calculate and update the average color and brightness of a group device from its member light states.

		Args:
		    deviceId (int): the Indigo device ID

		Returns:
		    None
		"""
		try:
			device = self.deviceCopiesFromIndigo[deviceId]
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			if "colorRed" not in device.states: return 
	
			# Get the light ids
			lightIds = device.states.get('lightIds', "0").strip(",").split(",")
			if lightIds == []: return
			rgbVal = [0,0,0]
			nLights = 0.
			stateUpdateList	= list()
			brightnessLevel = 0
			totalLumen = 0


			if self.decideMyLog("CalculateGroupColor"): self.indiLOG.log(self.sendDeviceUpdatesTo,"calculateGroupColor group:  {} lightIds:{},".format( device.name, lightIds))
			totalTemp  = 0
			nTempLights = 0
			for devid in self.deviceCopiesFromIndigo:
				dev = self.deviceCopiesFromIndigo[devid]
				#if doPrint: self.indiLOG.log(20,"calculateGroupColor dev {}, #:{}".format(dev.name, dev.states.get("bridge","")))
				if  str(dev.states.get("bridge","")) != hubNumber: continue
				id_v1 = dev.states.get("id_v1","").split("/")
				if len(id_v1) != 3: continue
				if id_v1[1] != "lights": continue
				if id_v1[2] not in lightIds: continue
				# found a light member of this group device
				if self.decideMyLog("CalculateGroupColor"): self.indiLOG.log(self.sendDeviceUpdatesTo,"calculateGroupColor {:30}, onState:{}".format(dev.name[:30], dev.onState ))
				if not dev.onState: continue
				#if self.decideMyLog("CalculateGroupColor"): self.indiLOG.log(20,"calculateGroupColor {}".format(dev.onState))
				totalLumen += dev.states.get('lumen', 0)
				if dev.deviceTypeId in ["hueBulb","hueLightStrips", "hueLivingColorsBloom"]:
					nLights += 1.
					rgbVal[0] += dev.states["colorRed"]
					rgbVal[1] += dev.states["colorGreen"]
					rgbVal[2] += dev.states["colorBlue"]
					brightnessLevel += dev.states["brightnessLevel"]
					if self.decideMyLog("CalculateGroupColor"): self.indiLOG.log(self.sendDeviceUpdatesTo,"calculateGroupColor     RGB   rgbVal:{},  brightnessLevel:{}; RGB:{}, {}, {} ".format(rgbVal, brightnessLevel, dev.states["colorRed"], dev.states["colorGreen"], dev.states["colorBlue"]))
					# Collect colorTemp only from lights actually in white/ct mode. A light showing a
					# colour (colorMode "hs"/"xy") has no meaningful white temperature, and including it
					# dragged the group's averaged colorTemp far off (e.g. two 2890K white lights + two
					# colour lights carrying a stale ~380K ct averaged to ~1635K instead of 2890K).
					if dev.states.get("colorMode","") == "ct":
						ct = dev.states.get("colorTemp", 0)
						if ct > 0:
							totalTemp  += ct
							nTempLights += 1

				elif dev.deviceTypeId in ["hueLivingWhites"]:
					nLights += 1.
					rgbVal[0] += dev.states["brightnessLevel"]
					rgbVal[1] += dev.states["brightnessLevel"]
					rgbVal[2] += dev.states["brightnessLevel"]
					brightnessLevel += dev.states["brightnessLevel"]
					if self.decideMyLog("CalculateGroupColor"): self.indiLOG.log(self.sendDeviceUpdatesTo,"calculateGroupColor     BRI   rgbVal:{},  brightnessLevel:{}; BRI:{}".format(rgbVal, brightnessLevel, dev.states["brightnessLevel"]))

				elif dev.deviceTypeId in ["hueAmbiance"]:
					# calculate_total_rgb returns 0-255; scale to 0-100 to match
					# the rest of the brightness/colour pipeline.
					colorT = dev.states.get("colorTemp", 3000)
					_rgb255 = calculate_total_rgb([], [colorT])
					rgb = tuple(int(c * 100 / 255 + 0.5) for c in _rgb255)
					nLights += 1.
					rgbVal[0] += rgb[0]
					rgbVal[1] += rgb[1]
					rgbVal[2] += rgb[2]
					v = int( (rgb[0] + rgb[1] + rgb[2]) / 3. +0.5)
					brightnessLevel += v
					if self.decideMyLog("CalculateGroupColor"): self.indiLOG.log(self.sendDeviceUpdatesTo,"calculateGroupColor     TEMP  rgbVal:{},  brightnessLevel:{}; colorT:{}, RGB:{}, BRI:{}".format(rgbVal, brightnessLevel, colorT, rgb, v))
					# hueAmbiance is always in ct mode
					if colorT > 0:
						totalTemp  += colorT
						nTempLights += 1

				elif dev.deviceTypeId in ["relay"]:
					nLights += 1.
					if dev.onState: v = 100.
					else: v = 0
					rgbVal[0] += v
					rgbVal[1] += v
					rgbVal[2] += v
					brightnessLevel += v
					if self.decideMyLog("CalculateGroupColor"): self.indiLOG.log(self.sendDeviceUpdatesTo,"calculateGroupColor     ONOff rgbVal:{},  brightnessLevel:{}, BRI:{}".format(rgbVal, brightnessLevel, v))

			if self.decideMyLog("CalculateGroupColor"): self.indiLOG.log(self.sendDeviceUpdatesTo,"calculateGroupColor nLights:{}".format(nLights ))
			if nLights == 0:
				# no member light is on -> the whole group is off. The member loop skips off lights, so
				# without this the group device kept its last (on) brightnessLevel and Indigo still showed
				# it on after an all-off command (e.g. switching a Zone off). Set it to 0 so the dimmer
				# device goes off (Indigo derives onState from brightnessLevel).
				stateUpdateList.append({"key":"brightnessLevel", "value": 0 } )
				stateUpdateList.append({"key":"brightness_on",   "value": 0 } )
				stateUpdateList.append({"key":"lumen",           "value": 0, "uiValue": "0" } )
				for st in ("colorRed","colorGreen","colorBlue","redLevel","greenLevel","blueLevel"):
					stateUpdateList.append({"key": st, "value": 0 } )
				self.updateDeviceState(device, stateUpdateList, calledFrom="calculateGroupColor(all-off)",
					uiImage=indigo.kStateImageSel.DimmerOff)
				return

			brightnessLevel = max(0,int(brightnessLevel/nLights +0.5))
			stateUpdateList.append({"key":"brightnessLevel", "value": brightnessLevel } )
			stateUpdateList.append({"key":"brightness_on", "value": brightnessLevel } )
			stateUpdateList.append({"key":"lumen", "value": totalLumen, "uiValue": str(totalLumen)} )
			
			states = ["colorRed", "colorGreen", "colorBlue"]
			states2 = ["redLevel", "greenLevel", "blueLevel"]
			
			for ii in range(3):
				rgbVal[ii] /= nLights
				rgbVal[ii] = min(100, max(0,int(rgbVal[ii] +0.5)))
				stateUpdateList.append({"key":states[ii], "value":rgbVal[ii] } )
				stateUpdateList.append({"key":states2[ii], "value":rgbVal[ii] } )

			if nTempLights > 0:
				avgTemp = int(round(totalTemp / nTempLights))
				stateUpdateList.append({"key": "colorTemp",        "value": avgTemp, "uiValue": "{}".format(avgTemp)})
				stateUpdateList.append({"key": "whiteTemperature", "value": avgTemp, "uiValue": "{}".format(avgTemp)})
				if self.decideMyLog("CalculateGroupColor"): self.indiLOG.log(self.sendDeviceUpdatesTo,"calculateGroupColor     colorTemp avg:{} from {} lights".format(avgTemp, nTempLights))

			if self.decideMyLog("CalculateGroupColor"): self.indiLOG.log(self.sendDeviceUpdatesTo,"calculateGroupColor  oldlevels:{}, {}, {}, {},".format( device.states.get("colorRed","--"), device.states.get("colorGreen","--"), device.states.get("colorBlue","--"), device.states.get("brightnessLevel","--")))
			if self.decideMyLog("CalculateGroupColor"): self.indiLOG.log(self.sendDeviceUpdatesTo,"calculateGroupColor stateUpdateList:{}, ".format(stateUpdateList))

			self.updateDeviceState(device, stateUpdateList, calledFrom="calculateGroupColor",
				uiImage=indigo.kStateImageSel.DimmerOn if brightnessLevel > 0 else indigo.kStateImageSel.DimmerOff)

			# Propagate to sibling groups only when colorTemp actually changed.
			# Using a ct-changed guard instead of a time-window prevents ping-pong
			# (Zone→Room→Zone→…) while still ensuring a correct second propagation
			# when Zone itself was corrected by a later V1 poll.
			ctChanged = any(s.get('key') == 'colorTemp' for s in stateUpdateList)
			if ctChanged:
				lightIdSet = set(lightIds) - {"", "0"}
				_dat = getattr(self, 'delayedActionThread', None)
				if _dat and lightIdSet:
					_queue = _dat.get('actions')
					if _queue is not None:
						for sibDevId in list(self.deviceCopiesFromIndigo):
							if sibDevId == deviceId: continue
							sib = self.deviceCopiesFromIndigo[sibDevId]
							if sib.deviceTypeId != "hueGroup": continue
							if str(sib.states.get("bridge", "")) != hubNumber: continue
							sibLights = set(sib.states.get("lightIds","").strip(",").split(",")) - {"", "0"}
							if not sibLights & lightIdSet: continue
							lookupColors = sib.pluginProps.get("lookupColors", "calculate")
							if lookupColors not in ("calculate", "readv1", "compare"): continue
							token = time.time()
							self._latestGroupActionToken[sibDevId] = token
							if lookupColors == "readv1":
								_queue.put({"executionTime": time.time()+0.1, "getGroupV1Data":           sibDevId, "token": token})
							elif lookupColors == "calculate":
								_queue.put({"executionTime": time.time()+0.1, "calculateGroupColor":      sibDevId, "token": token})
							elif lookupColors == "compare":
								_queue.put({"executionTime": time.time()+0.5, "compareGroupCalculations": sibDevId, "token": token})
							if self.decideMyLog("CalculateGroupColor"):
								self.indiLOG.log(self.sendDeviceUpdatesTo,"calculateGroupColor  propagated to sibling group:{} ({})".format(sib.name, sibDevId))


		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return


	# Get Group Status
	########################################
	def getGroupStatus(self, deviceId):
		"""
		Fetch group status from the Hue bridge and update the Indigo group device states.

		Args:
		    deviceId (int): the Indigo device ID

		Returns:
		    None
		"""
		# Get group status.

		device = self.deviceCopiesFromIndigo[deviceId]
		hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
		if not paired: return
		# Get the groupId from the device properties.
		groupId = device.pluginProps.get('groupId', -1)


		if int(groupId) < 0: return
		# Debounce: coalesce several group updates arriving within ~1 s into a single V1 read. The
		# scheduled read runs 1 s after an event; by then a burst has settled, so a V1 read done less
		# than 1 s ago already reflects the latest state and another fetch would be redundant.
		now = time.time()
		if now - self._lastV1GroupRead.get(deviceId, 0.) < 1.0:
			return
		self._lastV1GroupRead[deviceId] = now
		retCode, group, errorsDict =  self.commandToHub_HTTP( hubNumber, "groups/{}".format(groupId))
		if not retCode:
				return
		'''
		### Parse Data
		#
		# Sanity check the returned data first.
		try:
			# If the group variable is a list, then there were processing errors.
			errorDict = group[0]
			self.doErrorLog("Error retrieving Hue groups device status: >>{}<< for device :{}".format(errorDict['error']['description'], device.name))
			return
		except KeyError:
			errorDict= list()
			# If there was a KeyError, then there were no processing errors.

		# Call the method to update the Indigo device with the Hue group data.
		self.allV1Data[hubNumber]['groups'][groupId] = bulb
		'''
		ctBefore = device.states.get('colorTemp', 0)
		self.parseOneHueGroupDataV1(group, device)
		# Re-read to see if ct changed after the V1 parse.
		device = self.deviceCopiesFromIndigo.get(device.id, device)
		ctAfter  = device.states.get('colorTemp', 0)
		if ctAfter != ctBefore:
			# Propagate the updated ct to sibling groups that share lights.
			lightIds = device.states.get('lightIds', "").strip(",").split(",")
			lightIdSet = set(lightIds) - {"", "0"}
			_dat = getattr(self, 'delayedActionThread', None)
			if _dat and lightIdSet:
				_queue = _dat.get('actions')
				if _queue is not None:
					for sibDevId in list(self.deviceCopiesFromIndigo):
						if sibDevId == device.id: continue
						sib = self.deviceCopiesFromIndigo[sibDevId]
						if sib.deviceTypeId != "hueGroup": continue
						if str(sib.states.get("bridge", "")) != hubNumber: continue
						sibLights = set(sib.states.get("lightIds","").strip(",").split(",")) - {"", "0"}
						if not sibLights & lightIdSet: continue
						lookupColors = sib.pluginProps.get("lookupColors", "calculate")
						if lookupColors not in ("calculate", "readv1", "compare"): continue
						token = time.time()
						self._latestGroupActionToken[sibDevId] = token
						if lookupColors == "readv1":
							_queue.put({"executionTime": time.time()+0.1, "getGroupV1Data":           sibDevId, "token": token})
						elif lookupColors == "calculate":
							_queue.put({"executionTime": time.time()+0.1, "calculateGroupColor":      sibDevId, "token": token})
						elif lookupColors == "compare":
							_queue.put({"executionTime": time.time()+0.5, "compareGroupCalculations": sibDevId, "token": token})
		return


	# Compare Group Calculations
	########################################
	def compareGroupCalculations(self, deviceId, noPropagate=False):
		"""
		Compare V1 API group values with locally calculated group values and log differences.

		Fetches the group state from the Hue V1 API (same path as getGroupStatus /
		parseOneHueGroupDataV1) and independently calculates the group state from the
		cached member light states (same path as calculateGroupColor).  Neither path
		writes to the Indigo device — values are only logged for comparison.

		Args:
		    deviceId (int): the Indigo device ID of the group device

		Returns:
		    None
		"""
		try:
			device = self.deviceCopiesFromIndigo[deviceId]
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			groupId = device.pluginProps.get('groupId', -1)
			if int(groupId) < 0: return

			# ── Path B: local snapshot first — before any I/O that could take time ─
			# Snapshotting now ensures the local values are consistent with the moment
			# this method was called, not with whenever the HTTP round-trip finishes.
			lightIds = device.states.get('lightIds', '0').strip(',').split(',')
			calc_rgbVal     = [0, 0, 0]
			calc_brightness = 0
			calc_nLights    = 0.
			calc_lightNames = []

			for devid in self.deviceCopiesFromIndigo:
				dev = self.deviceCopiesFromIndigo[devid]
				if str(dev.states.get('bridge', '')) != hubNumber: continue
				id_v1 = dev.states.get('id_v1', '').split('/')
				if len(id_v1) != 3: continue
				if id_v1[1] != 'lights': continue
				if id_v1[2] not in lightIds: continue
				if not dev.onState: continue

				if dev.deviceTypeId in ['hueBulb', 'hueLightStrips', 'hueLivingColorsBloom']:
					calc_nLights += 1.
					calc_rgbVal[0] += dev.states['colorRed']
					calc_rgbVal[1] += dev.states['colorGreen']
					calc_rgbVal[2] += dev.states['colorBlue']
					calc_brightness += dev.states['brightnessLevel']
					calc_lightNames.append("{}(RGB bri={} r={} g={} b={})".format(
						dev.name, dev.states['brightnessLevel'],
						dev.states['colorRed'], dev.states['colorGreen'], dev.states['colorBlue']))
				elif dev.deviceTypeId in ['hueLivingWhites']:
					calc_nLights += 1.
					v = dev.states['brightnessLevel']
					calc_rgbVal[0] += v;  calc_rgbVal[1] += v;  calc_rgbVal[2] += v
					calc_brightness += v
					calc_lightNames.append("{}(W bri={})".format(dev.name, v))
				elif dev.deviceTypeId in ['hueAmbiance']:
					colorT = dev.states.get('colorTemp', 3000)
					_rgb255 = calculate_total_rgb([], [colorT])
					rgb_scaled = tuple(int(c * 100 / 255 + 0.5) for c in _rgb255)
					calc_nLights += 1.
					calc_rgbVal[0] += rgb_scaled[0];  calc_rgbVal[1] += rgb_scaled[1];  calc_rgbVal[2] += rgb_scaled[2]
					calc_brightness += int((rgb_scaled[0] + rgb_scaled[1] + rgb_scaled[2]) / 3. + 0.5)
					calc_lightNames.append("{}(CT {}K→r={} g={} b={})".format(
						dev.name, colorT, rgb_scaled[0], rgb_scaled[1], rgb_scaled[2]))
				elif dev.deviceTypeId in ['relay']:
					calc_nLights += 1.
					v = 100. if dev.onState else 0.
					calc_rgbVal[0] += v;  calc_rgbVal[1] += v;  calc_rgbVal[2] += v
					calc_brightness += v
					calc_lightNames.append("{}(relay on={})".format(dev.name, dev.onState))

			if calc_nLights > 0:
				calc_brightnessLevel = max(0, int(calc_brightness / calc_nLights + 0.5))
				calc_colorRed   = min(100, max(0, int(calc_rgbVal[0] / calc_nLights + 0.5)))
				calc_colorGreen = min(100, max(0, int(calc_rgbVal[1] / calc_nLights + 0.5)))
				calc_colorBlue  = min(100, max(0, int(calc_rgbVal[2] / calc_nLights + 0.5)))
				# derive CCT from the averaged RGB — same method as calculateGroupColor
				r_lin = (calc_colorRed   / 100.0) ** 2.2
				g_lin = (calc_colorGreen / 100.0) ** 2.2
				b_lin = (calc_colorBlue  / 100.0) ** 2.2
				X =  0.716105 * r_lin + 0.258187 * g_lin
				Y =  0.100930 * r_lin + 0.724938 * g_lin + 0.051781 * b_lin
				Z =  0.147186 * r_lin + 0.016875 * g_lin + 0.773429 * b_lin
				denom = X + Y + Z
				if denom > 0:
					cx = X / denom
					cy = Y / denom
					n  = (cx - 0.3320) / (0.1858 - cy) if (0.1858 - cy) != 0 else 0
					calc_colorTemp = int(round(449 * n**3 + 3525 * n**2 + 6823.3 * n + 5520.33))
					calc_colorTemp = max(1000, min(12000, calc_colorTemp))
				else:
					calc_colorTemp = 0
			else:
				calc_brightnessLevel = calc_colorRed = calc_colorGreen = calc_colorBlue = calc_colorTemp = 0

			# ── Path A: V1 API — 1 s after local snapshot to let bridge settle its group aggregate ─
			time.sleep(1.0)
			retCode, group, errorsDict = self.commandToHub_HTTP(hubNumber, "groups/{}".format(groupId))
			if not retCode:
				self.indiLOG.log(30, "compareGroupCalculations: failed to fetch group {} from bridge {}".format(groupId, hubNumber))
				return

			api_brightness_raw  = group['action'].get('bri', 0)
			api_onState         = group['action'].get('on', False)
			api_hue_raw         = group['action'].get('hue', 10920)
			api_sat_raw         = group['action'].get('sat', 0)
			api_colorTemp_raw   = group['action'].get('ct', 0)

			api_brightnessLevel = int(round(api_brightness_raw * 100.0 / 255.0))
			if api_brightnessLevel == 0 and api_brightness_raw > 0:
				api_brightnessLevel = 1
			hsb = HSVColor(api_hue_raw / 182.0, api_sat_raw / 255.0, api_brightness_raw / 255.0)
			rgb = hsb.convert_to('rgb', rgb_type='wide_gamut_rgb')
			api_colorRed   = int(rgb.rgb_r * self.rgbIndigoMax / self.rgbmaxAPi1 + 0.5)
			api_colorGreen = int(rgb.rgb_g * self.rgbIndigoMax / self.rgbmaxAPi1 + 0.5)
			api_colorBlue  = int(rgb.rgb_b * self.rgbIndigoMax / self.rgbmaxAPi1 + 0.5)
			api_colorTemp  = int(round(1000000.0 / api_colorTemp_raw)) if api_colorTemp_raw > 0 else 0
			if not api_onState:
				api_colorRed = api_colorGreen = api_colorBlue = api_brightnessLevel = 0

			# ── Log comparison ───────────────────────────────────────────────
			fields = [
				('brightnessLevel', api_brightnessLevel, calc_brightnessLevel),
				('colorRed',        api_colorRed,        calc_colorRed),
				('colorGreen',      api_colorGreen,      calc_colorGreen),
				('colorBlue',       api_colorBlue,       calc_colorBlue),
				('colorTemp (K)',   api_colorTemp,       calc_colorTemp),
			]

			lines = ["compareGroupCalculations  group:{} ({})  bridge:{}  nLightsOn:{:.0f}".format(
				device.name, groupId, hubNumber, calc_nLights)]
			lines.append("  {:20s}  {:>8s}  {:>8s}  {}".format("state", "V1-API", "local", "diff?"))
			lines.append("  " + "-" * 48)
			for name, api_val, calc_val in fields:
				diff = "  ***" if api_val != calc_val else ""
				lines.append("  {:20s}  {:>8}  {:>8}{}".format(name, api_val, calc_val, diff))
			lines.append("  V1-API action: bri={} hue={} sat={} ct={} on={}".format(
				api_brightness_raw, api_hue_raw, api_sat_raw, api_colorTemp_raw, api_onState))
			for ln in calc_lightNames:
				lines.append("  light: " + ln)

			self.indiLOG.log(20, "\n".join(lines))

			# Propagate to sibling groups so their compare log also fires.
			# noPropagate=True is set for sibling-triggered runs to prevent ping-pong.
			if not noPropagate:
				device = self.deviceCopiesFromIndigo[deviceId]
				hubNumber, _ip, _host, paired = self.getIdsFromDevice(device)
				if paired:
					lightIds   = device.states.get('lightIds', "").strip(",").split(",")
					lightIdSet = set(lightIds) - {"", "0"}
					_dat = getattr(self, 'delayedActionThread', None)
					if _dat and lightIdSet:
						_queue = _dat.get('actions')
						if _queue is not None:
							for sibDevId in list(self.deviceCopiesFromIndigo):
								if sibDevId == deviceId: continue
								sib = self.deviceCopiesFromIndigo[sibDevId]
								if sib.deviceTypeId != "hueGroup": continue
								if str(sib.states.get("bridge", "")) != hubNumber: continue
								sibLights = set(sib.states.get("lightIds","").strip(",").split(",")) - {"", "0"}
								if not sibLights & lightIdSet: continue
								lookupColors = sib.pluginProps.get("lookupColors", "calculate")
								if lookupColors not in ("calculate", "readv1", "compare"): continue
								token = time.time()
								self._latestGroupActionToken[sibDevId] = token
								if lookupColors == "readv1":
									_queue.put({"executionTime": time.time()+0.1, "getGroupV1Data":           sibDevId, "token": token})
								elif lookupColors == "calculate":
									_queue.put({"executionTime": time.time()+0.1, "calculateGroupColor":      sibDevId, "token": token})
								elif lookupColors == "compare":
									_queue.put({"executionTime": time.time()+0.5, "compareGroupCalculations": sibDevId, "token": token, "noPropagate": True})

		except Exception:
			self.indiLOG.log(40, "", exc_info=True)
		return


	# Get Sensor Status
	########################################
	def getSensorStatus(self, deviceId):
		"""
		Fetch sensor status from the Hue bridge and update the Indigo sensor device states.

		Args:
		    deviceId (int): the Indigo device ID

		Returns:
		    None
		"""
		# Get sensor status.

		device = self.deviceCopiesFromIndigo[deviceId]
		hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
		if not paired: return
		# Get the sensorId from the device properties.
		sensorId = device.pluginProps.get('sensorId', -1)
		# if the sensorId exists, get the sensor status.
		if int(sensorId) < 0: return
		retCode, sensor, errorsDict =  self.commandToHub_HTTP( hubNumber, "sensors/{}".format(sensorId))
		if not retCode:
			return


		### Parse Data
		#
		# Sanity check the returned data first.
		try:
			# If the sensor variable is a list, then there were processing errors.
			errorDict = sensor[0]
			self.doErrorLog("Error retrieving Hue sensor device status: >>{}<< for device :{}".format(errorDict['error']['description'], device.name))
			return
		except KeyError:
			errorDict= list()
			# If there was a KeyError, then there were no processing errors.

		# Call the method to update the Indigo device with the Hue device info.
		self.allV1Data[hubNumber]['sensors'][sensorId] = sensor
		self.parseOneHueSensorDataV1(hubNumber, sensor, device)

		return

	# prepHpptCallV2
	########################################
	def prepHpptCallV2(self, hubNumber, device, requestData, commandType="put", doPrint=False):
		"""
		Look up the V2 API service endpoint for a device and send an HTTP PUT or DELETE request.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    device (indigo.device): the Indigo device object being acted upon
		    requestData (str): JSON payload string to send with the API call
		    commandType (str, default "put"): HTTP method string ('get', 'put', 'post')
		    doPrint (bool, default False): if True, log the HTTP request/response details

		Returns:
		    dict: parsed JSON response from the bridge, or None/empty string on failure
		"""
		try:
			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:	sendLog = 20
			else: 										sendLog = self.sendDeviceUpdatesTo

			doPrint0 = doPrint or logChanges
			requestData = json.dumps(requestData )  
			idv1 = device.states.get('id_v1', '/lights/')  # /light/1...9999
			try: dTypeV1 = idv1.split("/")[1]
			except: dTypeV1 = "None"
			dType = ""
			ownerId = None
			ownerIdStates = device.states.get('ownerId','')
			serviceType = device.states.get('serviceType','')
			devtype  = device.states.get('type','')
			
			if doPrint0: self.indiLOG.log(sendLog,"prepHpptCallV2. device{}, json:{}, devTID:{}, serviceType:{}, ownerId states:{}, devtype:{}, dTypeV1:{}, idv1:{}".format(device.name, requestData, device.deviceTypeId, serviceType, ownerIdStates, devtype, dTypeV1, idv1))

			if dType == "" and  dTypeV1 != "None" and serviceType in self.allV2Data[hubNumber]['services'] and ownerIdStates in  self.allV2Data[hubNumber]['services'][serviceType]:
				dType = dTypeV1
				ownerId = ownerIdStates

			if dType == "" and str(dTypeV1) != "None":
				if dTypeV1 == "sensors":
					if device.deviceTypeId == "hueMotionSensor":
							dType = "motion"
							ownerId = self.getOwnerIdforServiceInDevice(hubNumber, device, dType, doPrint=True)
					elif device.deviceTypeId == "hueMotionTemperatureSensor":
							dType = "temperature"
							ownerId = device.states["ownerId"]
					elif device.deviceTypeId == "hueMotionLightSensor":
							dType = "light_level"
							ownerId = device.states["ownerId"]
					else:
						if doPrint0: self.indiLOG.log(sendLog,"prepHpptCallV2.  devicetype not found")

			if dType == "" and str(dTypeV1) == "lights" and ownerIdStates in  self.allV2Data[hubNumber]['devices'] and "light" in  self.allV2Data[hubNumber]['devices'][ownerIdStates]['services']:
				ownerId = self.allV2Data[hubNumber]['devices'][ownerIdStates]['services']['light'][0]
				dType = 'light'
					

			if dType == "" and str(dTypeV1) != "None" and devtype.lower() == "room":
				if ownerIdStates in self.allV2Data[hubNumber]['services']["room"]:
					services = self.allV2Data[hubNumber]['services']["room"][ownerIdStates]['services']
					if doPrint0: self.indiLOG.log(sendLog,f"prepHpptCallV2.  into room, services:{services}, {serviceType in services}")
					for xx in services:
						if xx['rtype'] == serviceType:
							dType = serviceType
							ownerId =  xx['rid']
							break
				else:
					for uid in self.allV2Data[hubNumber]['services']["room"]:
						for xx in self.allV2Data[hubNumber]['services']["room"][uid]['services']:
							if xx['rid'] == ownerIdStates:
								dType = xx['rtype']
								ownerId =  xx['rid']
							

						
			if dType == "" and str(dTypeV1) != "None" and devtype.lower() == "zone":
				if ownerIdStates in self.allV2Data[hubNumber]['services']["zone"]:
					services = self.allV2Data[hubNumber]['services']["zone"][ownerIdStates]['services']
					if doPrint0: self.indiLOG.log(sendLog,"prepHpptCallV2. services:{}".format(services))
					for xx in services:
						if xx['rtype'] == serviceType:
							dType = serviceType
							ownerId =  xx['rid']
							break
				else:
					for uid in self.allV2Data[hubNumber]['services']["zone"]:
						for xx in self.allV2Data[hubNumber]['services']["zone"][uid]['services']:
							if xx['rid'] == ownerIdStates:
								dType = xx['rtype']
								ownerId =  xx['rid']
					
						
			if dType == "" and str(dTypeV1) == "None" and serviceType == "convenience_area_motion":
				if doPrint0: self.indiLOG.log(sendLog,"prepHpptCallV2. convenience_area_motion  ok?:{}".format( ownerIdStates in self.allV2Data[hubNumber]['services']["motion_area_configuration"]))
				if ownerIdStates in self.allV2Data[hubNumber]['services']["motion_area_configuration"]:
					services = self.allV2Data[hubNumber]['services']["motion_area_configuration"][ownerIdStates]['services']
					for xx in services:
						if xx['rtype'] == "convenience_area_motion":
							dType = "convenience_area_motion"
							ownerId =  xx['rid']
							break
						
			if dType == "" and str(dTypeV1) == "None" and serviceType == "grouped_motion":
				if doPrint0: self.indiLOG.log(sendLog,"prepHpptCallV2. grouped_motion  ok?:{}".format( ownerIdStates in self.allV2Data[hubNumber]['services']["grouped_motion"]))
				if ownerIdStates in self.allV2Data[hubNumber]['services']["grouped_motion"]:
					dType = "grouped_motion"
					ownerId =  ownerIdStates
					
					
					
			if doPrint0: self.indiLOG.log(sendLog,"prepHpptCallV2.  dType:{}, ownerId:{}".format(dType, ownerId))
			if str(ownerId) == "None":
				self.indiLOG.log(30,"prepHpptCallV2: could not resolve endpoint for device:{} (devTypeId:{}, id_v1:{}, serviceType:{}, devtype:{}, ownerId states:{})".format(
					device.name, device.deviceTypeId, idv1, serviceType, devtype, ownerIdStates))
				return ""
			endPoint = "resource/"+dType+"/"+ownerId
			return self.doApiV2httpCall(hubNumber, endPoint, commandType=commandType, device=device, requestData=requestData, doPrint=doPrint0)

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return None

	# _isQueueFull / _queueFullWait  (helpers for the V2 "command queue is full" resend)
	########################################
	def _isQueueFull(self, responseData):
		"""True if the bridge refused the command because the per-light command queue is full."""
		try:
			for e in responseData.get("errors", []) if isinstance(responseData, dict) else []:
				if isinstance(e, dict) and "command queue is full" in "{}".format(e.get("description", "")).lower():
					return True
		except Exception:
			pass
		return False

	def _queueFullWait(self, requestData):
		"""Seconds to wait before resending a queue-full command: the transition time (dynamics.duration,
		ms) plus a small margin so the light finishes its current transition. Clamped to a sane range;
		defaults to the Hue default transition (0.4 s) when the command carries no duration."""
		try:
			d = json.loads(requestData) if isinstance(requestData, (str, bytes, bytearray)) else (requestData or {})
			dur = d.get("dynamics", {}).get("duration", None)
			secs = (float(dur) / 1000.0) if dur is not None else 0.4
		except Exception:
			secs = 0.4
		return min(max(secs + 0.15, 0.3), 6.0)

	# doApiV2httpCall
	########################################
	def doApiV2httpCall(self, hubNumber, endpoint, device="", commandType="put", requestData="{}", doPrint=False, triesLeft=None):
		"""
		Send an HTTP PUT or DELETE to a V2 API endpoint on the bridge and return the parsed JSON response.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    endpoint (str): the API v2 endpoint path
		    commandType (str, default "put"): HTTP method string ('get', 'put', 'post')
		    requestData (str, default "{}"): JSON payload string to send with the API call
		    doPrint (bool, default False): if True, log the HTTP request/response details

		Returns:
		    dict: parsed JSON response from the bridge, or empty dict on error
		"""
		try:
			if device == "": 
				logChanges = False
				sendLog = self.sendDeviceUpdatesTo
			else:
				logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
				if self.trackSpecificDevice == device.id:	sendLog = 20
				else: 										sendLog = self.sendDeviceUpdatesTo

			doPrint0 = doPrint or logChanges
			if doPrint0 or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting doApiV2httpCall. endpoint:{}, json:{}".format(endpoint, requestData))
			ipAddress = self.ipAddresses[hubNumber]
			if ipAddress is None:
				self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com")
				return dict()

		# Make sure a scene ID was sent.
			# Create the command.
			command = self.httpS[self.hubVersion[hubNumber]]+"://"+self.ipAddresses[hubNumber]+"/clip/v2/"+endpoint
			headers = { "hue-application-key": self.hostIds[hubNumber]}

			if doPrint0 or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Sending URL request: {},type:{}, json:{} headers:{}".format(command, commandType, requestData, headers) )

			try:
				responseData = dict()	# stays empty for unsupported commandTypes
				if commandType  == "put":
					self.setBridgeBusy(hubNumber, command,calledFrom="doApiV2Call")
					r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout, headers=headers)
					self.resetBridgeBusy(hubNumber, command, len(r.content))
					responseData = json.loads(r.content)
				if commandType  == "delete":
					self.setBridgeBusy(hubNumber, command,calledFrom="doApiV2Call")
					r = self._getBridgeSession(hubNumber).delete(command, data=requestData, timeout=kTimeout, headers=headers)
					self.resetBridgeBusy(hubNumber, command, len(r.content))
					responseData = json.loads(r.content)
				try:
					errs = responseData.get("errors", []) if isinstance(responseData, dict) else []
					if errs:
						codes = {e.get('error_code', '') for e in errs if isinstance(e, dict)}
						# resolve the target device from the response data rid, if present
						rid = ""
						try:	rid = responseData.get('data', [{}])[0].get('rid', "")
						except Exception:	rid = ""
						dev = self.deviceCopiesFromIndigo.get(self.serviceidToIndigoId.get(hubNumber, {}).get(rid))
						if codes == {"communication_error"}:
							# the bridge can't currently reach this Zigbee device (light off at the wall, out of
							# mesh range, failing bulb); it accepted the command but it may not take effect.
							# Log one concise warning and surface it on the Indigo device, instead of dumping the
							# raw response. The next zigbee_connectivity event / status read clears it.
							name = dev.name if dev is not None else (rid or "?")
							self.indiLOG.log(30,"Hue bridge: device \"{}\" unreachable (communication_error); command {} may not have taken effect".format(name, requestData))
							if dev is not None:
								try:
									dev.setErrorStateOnServer("unreachable")
									if 'online' in dev.states: self.updateDeviceState(dev, 'online', False)
								except Exception:	pass
						elif self._isQueueFull(responseData):
							# "command queue is full": the light is still busy with its previous transition, so the
							# bridge refused (and dropped) this command. Warn briefly, then resend it via the
							# delayed-action queue after ~ the transition time (from dynamics.duration) - non-blocking.
							tl = 3 if triesLeft is None else triesLeft
							if tl > 0:
								wait = self._queueFullWait(requestData)
								self.doErrorLog("Hue bridge {}: command queue full for {}, resending in {:.2f}s ({} tries left)".format(hubNumber, endpoint, wait, tl), level=30, key="queueFull-"+endpoint)
								devid = device.id if (device != "" and device is not None) else None
								try:
									self.delayedActionThread['actions'].put({"executionTime":time.time()+wait, "resendV2Command":{"hubNumber":hubNumber, "endpoint":endpoint, "commandType":commandType, "requestData":requestData, "devid":devid, "triesLeft":tl-1}})
								except Exception:
									self.indiLOG.log(30,"", exc_info=True)
							else:
								self.doErrorLog("Hue bridge {}: command queue still full for {} after retries, command dropped: {}".format(hubNumber, endpoint, requestData), level=30, key="queueFullGaveUp-"+endpoint)
						else:
							# other error codes -> keep the full response for diagnosis
							self.indiLOG.log(sendLog,"doApiV2httpCall: {}   {}; Got response {}".format(command, requestData, responseData))
				except Exception:
					self.indiLOG.log(30, "", exc_info=True)
				if doPrint0 or self.decideMyLog("ReadFromBridge") or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"doApiV2httpCall response: {}".format(responseData))
				return responseData


			except requests.exceptions.Timeout:
				self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(29)".format(ipAddress, kTimeout))
				self.resetBridgeBusy(hubNumber, "", 0)
				return dict()

			except requests.exceptions.ConnectionError:
				self._createBridgeSession(hubNumber, force=True)   # drop stale connection
				self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
				self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(30)".format(ipAddress))
				self.resetBridgeBusy(hubNumber, "", 0)
				return dict()

			if doPrint0 or self.decideMyLog("ReadFromBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Got response - {}".format(r.content) )



		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		except: pass
		return dict()



	# set hue sensor sensitivity
	########################################
	def setSensitivityActionV2(self, action, menuId):
		"""
		Action callback that delegates motion sensor sensitivity setting to setSensitivityV2.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    menuId (str): the menu item identifier string

		Returns:
		    None
		"""
		return self.setSensitivityV2(action.props,menuId)
	


	# set hue sensor sensitivity
	########################################
	def setSensitivityV2(self, valuesDict, menuId):
		"""
		Set motion sensor sensitivity level on the Hue bridge via V2 API.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    menuId (str): the menu item identifier string

		Returns:
		    None
		"""
		try:
			#self.indiLOG.log(20,f"setSensitivity: {valuesDict}")
	
			# Make sure a scene ID was sent.
			sensorId = int(valuesDict.get("sensorId",-1))
			if sensorId not in self.deviceCopiesFromIndigo:
				self.doErrorLog("No sensor selected.")
				return valuesDict
			device = self.deviceCopiesFromIndigo[sensorId]
			
			hubNumber = device.states['bridge']
			if self.apiVersion[hubNumber] != "2":
				self.doErrorLog("Only pro bridge supported.")
				return valuesDict

			sensitivity = int(valuesDict.get("sensitivity",2))
			if sensitivity not in range(0,5):
				self.doErrorLog("bad sensitivity not in range 1-4.")
				return valuesDict

			requestData =  {"sensitivity": { "sensitivity": sensitivity }}
			self.prepHpptCallV2(hubNumber, device, requestData, doPrint=False )
			
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

		return valuesDict		




	# activateScene: the live definition (V1 + V2) is further down in this file

	# getV2AllConfig
	########################################
	def getV2AllConfig(self, hubNumber, endpoint):
		"""
		Send HTTP GET to V2 API resource endpoint and return the parsed JSON response.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    endpoint (str): the API v2 endpoint path

		Returns:
		    dict: the full V2 API config data for the given endpoint
		"""

		errorsDict = dict()
		errDict1 = ""
		errDict2 = ""
		jsonData = dict()
		try:
			ipAddress = self.ipAddresses[hubNumber]
			if not self.isvalidIP(ipAddress):
				if ipAddress == "":
					return (False, "", errorsDict) # this happens during setup of hub, for some time ip number is not defined, suppress error msg
				errorText = self.doErrorLog("hub#:{} no valid IP number: >>{}<<".format(hubNumber, ipAddress))
				errorsDict[errDict1] = errorText
				errorsDict[errDict2] += errorsDict[errDict1]
				return (False, "", errorsDict)

			command = self.httpS[self.hubVersion[hubNumber]]+"://{}/clip/v2/{}".format(ipAddress, endpoint)
			headers = { "hue-application-key": self.hostIds[hubNumber]}
			if self.decideMyLog("Special"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Sending command request: {}, headers:{}".format(command, headers) )
			try:
				self.setBridgeBusy(hubNumber, command,calledFrom="getV2AllConfig")
				r = self._getBridgeSession(hubNumber).get(command, headers=headers, timeout=3.)
				self.resetBridgeBusy(hubNumber, command, len(r.content))
			except requests.exceptions.Timeout:
				errorText = self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on. (1)".format(ipAddress, kTimeout))
				errorsDict[errDict1] = errorText
				errorsDict[errDict2] += errorsDict[errDict1]
				self.resetBridgeBusy(hubNumber, "", 0)
				return (False, "", errorsDict)
			except requests.exceptions.ConnectionError:
				self._createBridgeSession(hubNumber, force=True)   # drop stale connection
				self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
				errorText = self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(2)".format(ipAddress))
				errorsDict[errDict1] = errorText
				errorsDict[errDict2] += errorsDict[errDict1]
				self.resetBridgeBusy(hubNumber, "", 0)
				return (False, "", errorsDict)
			except Exception :
				self.indiLOG.log(40,"", exc_info=True)
				self.resetBridgeBusy(hubNumber, "", 0)
				return (False, "", errorsDict)

			if self.decideMyLog("ReadFromBridge"): self.indiLOG.log(10,"Data from bridge: {}".format(r.content.decode("utf-8")) )
			# Convert the response to a Python object.
			try:
				if len(r.content) > 2:
					jsonData = json.loads(r.content)
				else:
					errorsDict[errDict1] = "Error retrieving Hue device data from bridge. See Indigo log."
					errorsDict[errDict2] += errorsDict[errDict1]
					return (False, "",  errorsDict)
			except Exception:
				# There was an error in the returned data.
				self.indiLOG.log(40,"", exc_info=True)
				errorsDict[errDict1] = "Error retrieving Hue device data from bridge. See Indigo log."
				errorsDict[errDict2] += errorsDict[errDict1]
				return (False, "",  errorsDict)
			self.resetBridgeBusy(hubNumber, "", 0)
			return True, jsonData, errorsDict
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		self.resetBridgeBusy(hubNumber, "", 0)
		return False, jsonData, errorsDict

	# fillAllDataV2
	########################################
	def fillAllDataV2(self,force=False):
		"""
		Fetch all V2 API resource data for each enabled V2 bridge and update allV2Data structures.

		Args:
		    force (bool, default False): if True, bypass timing throttles and force the operation

		Returns:
		    None
		"""

		anyChange = False
		for hubNumber in self.ipAddresses:
			if not self.isvalidIP(self.ipAddresses[hubNumber]): continue
			if self.apiVersion.get(hubNumber,None) != "2": continue
			if not self.hubIsEnabled[hubNumber]: continue

			if not force and not self.getDT(hubNumber, "v2"): continue

			self.lastTimeHTTPGet[hubNumber]['v2'] = time.time()

			if hubNumber not in self.allV2Data:
				self.allV2Data[hubNumber] = {"devices":dict(), "services":dict()}
				anyChange = True
			if "services" not in self.allV2Data[hubNumber]:
				self.allV2Data[hubNumber] = {"devices":dict(), "services":dict()}
			#self.indiLOG.log(30,"Starting fillAllDataV2 >>{}<<".format(str(self.allV2Data[hubNumber])[0:200] ))
			try:
				doPrint = False
				retCode, allV2Raw, errorsDict = self.getV2AllConfig(hubNumber, "resource")
				#self.indiLOG.log(20,"bridge#{}  V2 data data returned >{}<, errors:{}".format(hubNumber, str(responseData)[0:200], errorsDict ))
				if not retCode or allV2Raw.get("errors", list()) != list():
					self.indiLOG.log(30,"bridge#{}  data returned >{}<, errors:{}".format(hubNumber, str(allV2Raw)[0:200], errorsDict ))
					continue	# skip this bridge; keep refreshing the others
				#f = open(self.indigoPreferencesPluginDir+"allV2Raw.json","w")
				#f.write(json.dumps(allV2Raw, indent=2))
				#f.close()

				#self.indiLOG.log(30,"hubNumber:{}, allV2Data:{} ".format(hubNumber,  str(self.allV2Data)[0:200]))
				initDev = dict()
				initServiceId = dict()
				first = True
				newV2 = {"services":dict(), "devices":dict()}
				for bridgeObject in allV2Raw['data']:
					if bridgeObject.get("type",None) == "device":
						hueDeviceId = bridgeObject['id']
						id_v1 = bridgeObject.get("id_v1",None)
						if id_v1 is not None:
							xx, v1type, id1 = id_v1.split("/")
						else:
							xx, v1type, id1 = "","",""
						doPrint = id_v1 == "x/sensors/213" # or   hueDeviceId == "a5a0eb3e-98c3-4507-a2ed-a5b2263da3c"
						if doPrint: self.indiLOG.log(30," v1_id{}: bridgeObject:{} ".format( id_v1, str(bridgeObject) [0:150]))


						newV2['devices'][hueDeviceId] 					= {"services":dict(), "id_v1": id_v1}
						newV2['devices'][hueDeviceId]['product_data'] 	= bridgeObject.get("product_data", dict())
						newV2['devices'][hueDeviceId]['metadata'] 		= bridgeObject.get("metadata", dict())
						newV2['devices'][hueDeviceId]['identify'] 		= bridgeObject.get("identify", dict())
						newV2['devices'][hueDeviceId]['device_mode'] 	= bridgeObject.get("device_mode", dict())
						newV2['devices'][hueDeviceId]['indigoId'] 		= 0

						if "services" in bridgeObject:
							newV2['devices'][hueDeviceId]['services-raw'] = copy.copy(bridgeObject['services'])
							for service in bridgeObject['services']:
								if "rtype" in service:
									rtype = service['rtype']
									rid = service['rid']
									if rtype not in newV2['devices'][hueDeviceId]['services']:
										newV2['devices'][hueDeviceId]['services'][rtype] = list()
									newV2['devices'][hueDeviceId]['services'][rtype].append(rid)
						newV2['devices'][hueDeviceId]['services']['device'] = [hueDeviceId]

						modelId = newV2['devices'][hueDeviceId]['product_data'].get('model_id', '')
						indigoId = None
						for devId in self.deviceCopiesFromIndigo:
							dev = self.deviceCopiesFromIndigo[devId]
							props = dev.pluginProps
							hubNumberIndigo = dev.states.get('bridge',"")
							if hubNumberIndigo == hubNumber:
								for indigodevCat, huecat in _indigoDevIdtoV1Types:
									if huecat == v1type and indigodevCat in props:
										if id1 == props.get(indigodevCat,'-1'):
											indigoId = devId
											if doPrint: self.indiLOG.log(30," updating hueDeviceId: 1 {}: indigoId:{} ; name:{}, props:{}".format( hueDeviceId, indigoId, dev.name, props.get(indigodevCat,'-1')) )
											if "ownerId" in dev.states:
												if dev.states['ownerId'] != hueDeviceId:
													#self.indiLOG.log(30,"updating hueDeviceId: 1 {}: indigoId:{} ; name:{}".format( hueDeviceId, indigoId, dev.name) )
													pass
													#dev.updateStateOnServer('ownerId', hueDeviceId)
												if dev.states['id_v1'] != id_v1:
													self.updateDeviceState(dev, "id_v1", id_v1)
												self.deviceCopiesFromIndigo[devId] = dev
												if doPrint: self.indiLOG.log(30," updating hueDeviceId: 2 {}: indigoId:{} ; name:{}, ownerid:{}".format( hueDeviceId, indigoId, dev.name,dev.states['ownerId']) )
												for rtype in newV2['devices'][hueDeviceId]['services']:
													if not( modelId in kmodelWithChild and rtype in kmodelWithChild[modelId]):  # child services get mapped by their own setup methods
														serviceId = newV2['devices'][hueDeviceId]['services'][rtype][0]
														self.serviceidToIndigoId[hubNumber][serviceId] = devId
														if doPrint: self.indiLOG.log(30," updating hueDeviceId: 3 {}: service:{} ; serviceId:{}, devId:{}".format( hueDeviceId, rtype, serviceId, devId) )
												"""
												"""
											break
						first = False
						if indigoId is None:
							if hueDeviceId in self.allV2Data[hubNumber]['devices'] and  "indigoId" in self.allV2Data[hubNumber]['devices'][hueDeviceId]:
								newV2['devices'][hueDeviceId]['indigoId'] = self.allV2Data[hubNumber]['devices'][hueDeviceId]['indigoId']

						else:
							newV2['devices'][hueDeviceId]['indigoId'] = indigoId
						#if doPrint: self.indiLOG.log(30,"devices:::: v1_id{}: hueDeviceId:{}, name:{}    ownerId:{} ".format( id_v1, hueDeviceId, dev.name, dev.states['ownerId'] ))



				#we first need all dev data filled then the rest as we are cross linking to devcies
				for bridgeObject in allV2Raw['data']:
					servicetype =  bridgeObject.get("type",None)

					if servicetype in ['device']: continue 

					if servicetype not in _mapServiceTypetoV1Type:
						lookForIndigoId = False
					else:
						lookForIndigoId = True

					serviceId = bridgeObject['id']  ## rid = resouce id

					if "owner" in bridgeObject:
						owner = bridgeObject['owner'].get("rid",None)
					else:
						owner = None

					if "children" in bridgeObject:
						children = bridgeObject['children']
					else:
						children = None

					id_v1 =  bridgeObject.get("id_v1", None)
					if id_v1 is not None:
						xx, v1type, id1 = id_v1.split("/")
					else:
						xx, v1type, id1 = "","",""
					doPrint = id_v1 == "/sensors/214"

					if servicetype   not in newV2['services']:							newV2['services'][servicetype] 								= dict()
					if serviceId     not in newV2['services'][servicetype]:				newV2['services'][servicetype][serviceId] 					= dict()
					if "owner"       not in newV2['services'][servicetype][serviceId]:	newV2['services'][servicetype][serviceId]['owner'] 			= owner
					if "id_v1"       not in newV2['services'][servicetype][serviceId]:	newV2['services'][servicetype][serviceId]['id_v1'] 			= id_v1
					
					for yy in ['group', 'services']:
						if yy in newV2['services'][servicetype][serviceId]:
							temp = copy.copy(newV2['services'][servicetype][serviceId][yy])
							newV2['services'][servicetype][serviceId][yy] = dict()
							for xx in temp:
								newV2['services'][servicetype][serviceId][yy][xx['rtype']] = xx['rid']



					for xx in bridgeObject:
						if xx in ['id', 'id_v1']: continue
						else:
																											newV2['services'][servicetype][serviceId][xx] 				= bridgeObject[xx]

					if servicetype == "button":																newV2['services'][servicetype][serviceId]['buttonNumber'] 	= bridgeObject['metadata']['control_id']
					indigoId = None
					indigoIdV1 = None

					doPrint = id_v1 == "xx/groups/89" # or   hueDeviceId == "a5a0eb3e-98c3-4507-a2ed-a5b2263da3c"


					if doPrint: self.indiLOG.log(30,"services:::::0 v1_id{}:  v1type:{} serv:{} ".format( id_v1, v1type, newV2['services'][servicetype][serviceId] ))
					if v1type != "":
						indigodevCat = ""
						for xxx, huecat in _indigoDevIdtoV1Types: #  ==  bulbId, lights
							if huecat == v1type:
								indigodevCat = xxx
								break
						if doPrint: self.indiLOG.log(30,"services:::::1 v1_id{}:  indigodevCat:{} servicetype:{}".format( id_v1, indigodevCat , servicetype))
						if indigodevCat != "":
							if lookForIndigoId:
								initServiceId[serviceId] = True
								newV2['services'][servicetype][serviceId]['indigoId']  = ""
								if servicetype in self.allV2Data[hubNumber]['services'] and serviceId in self.allV2Data[hubNumber]['services'][servicetype]:
									indigoId = self.allV2Data[hubNumber]['services'][servicetype][serviceId].get('indigoId',0)
									newV2['services'][servicetype][serviceId]['indigoId'] = indigoId
									if doPrint: self.indiLOG.log(30,"services::2 indigoId {:20} = {}".format( indigoId, dev.name))
								for devId in self.deviceCopiesFromIndigo:
									dev = self.deviceCopiesFromIndigo[devId]
									id_v1dev = dev.states.get("id_v1")
									if id_v1dev != id_v1: continue
									props = dev.pluginProps
									if dev.states.get("bridge", "") == hubNumber:
										if doPrint: self.indiLOG.log(30,"services::3 indigodevC    {} ".format(  indigodevCat))
										newV2['services'][servicetype][serviceId]['indigoId'] = devId
										if devId not in self.deviceList:
											self.deviceList[devId] = {'typeId':dev.deviceTypeId, 'hubNumber':hubNumber, "indigoCat": _serviceTypesToIndigoClass.get(servicetype,None), "indigoV1Number":id1}
										if dev.deviceTypeId in kdevTypeIdWithChild and servicetype in kdevTypeIdWithChild[dev.deviceTypeId]: continue
										self.serviceidToIndigoId[hubNumber][serviceId] = devId
										old = dev.states.get('ownerId', "")
										if old != serviceId:
											#self.indiLOG.log(20,"services::4  dev:{:13}, servicetype:{}, ownerId.. new:{}, old:{}".format(  dev.id, servicetype,  serviceId,  dev.states.get("ownerId", "")))
											pass
											#dev.updateStateOnServer('ownerId',serviceId)
										break
							#if doPrint: self.indiLOG.log(30,"services:::5 v1_id:{}, servicetype:{},  v1type?{},  service:{} ".format( id_v1, servicetype, v1type  in _mapServiceTypetoV1Type, json.dumps(newV2['services'][servicetype][serviceId], sort_keys=True, indent=2) ))


				## now make this flat, forward and backwards

				temp = dict()
				temp2 = dict()
				for servicetype in newV2['services']:
						if servicetype not in temp2:
							temp2[servicetype] = list()
						for serviceId in newV2['services'][servicetype]:
							temp2[servicetype].append(serviceId)
							if "indigoId" in newV2['services'][servicetype][serviceId]:
								indigoId = newV2['services'][servicetype][serviceId]['indigoId']
								if indigoId not in temp:
									temp[indigoId] = dict()
								if 	servicetype not in temp[indigoId]:
									temp[indigoId][servicetype] = list()
								if serviceId not in temp[indigoId][servicetype]:
									temp[indigoId][servicetype].append(serviceId)
				self.indigoIdToService = copy.copy(temp)

				for sceneOwnerId in newV2['services'].get('scene', {}):
					scene = newV2['services']['scene'][sceneOwnerId]
					rtype  = scene['group']['rtype']
					rid = scene['group']['rid']
					scene['name'] = ""
					if rtype in newV2['services'] and rid in newV2['services'][rtype]:
						group = newV2['services'][rtype][rid]
						scene['name'] = rtype +"/" + group['metadata']['name']
					scene['name'] += "/" + scene['metadata']['name']
					scene['hubNumber'] = hubNumber
					self.scenesV2[hubNumber+"/"+sceneOwnerId] = scene

				anyChange = anyChange or self.compareDicts(self.allV2Data[hubNumber]['services'],newV2['services'],calledFrom="fillAllDataV2")
				self.allV2Data[hubNumber] = copy.copy(newV2)
				self.makeV2Devices(hubNumber, calledFrom="fillAllDataV2")
			except Exception:
				self.indiLOG.log(40,"", exc_info=True)
			## finished with hub

		if self.decideMyLog("WriteData"):
			if anyChange: self.saveFileTime = ['fillAllDataV2', time.time() + 2]
		return

	# compareDicts
	########################################
	def compareDicts(self, dict1, dict2, calledFrom=""):
		"""
		Return True if two dicts differ by comparing their JSON-serialized representations.

		Args:
		    dict1 (any): the dict1 value
		    dict2 (any): the dict2 value
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    bool: True if successful or condition met, False otherwise
		"""
		if len(dict1) != len(dict2): return True
		j1 = json.dumps(dict1,sort_keys=True)
		j2 = json.dumps(dict2,sort_keys=True)
		if len(j1) != len(j2): return True
		if j1 != j2: return True
		return False


	########################################################################################################################
	########################################
	########## navigate Dicts ##############
	########################################
	def getService(self, hubNumber, servicetype ):
		"""
		Return the services dict for a given service type from allV2Data for the specified bridge.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    servicetype (str): the Hue API v2 service type string

		Returns:
		    dict: the service data dict for the given service type, or None
		"""

		if hubNumber not in self.allV2Data: 									return dict()
		if "services" not in self.allV2Data[hubNumber]: 						return dict()
		if servicetype not in self.allV2Data[hubNumber]['services']: 			return dict()
		return 																	self.allV2Data[hubNumber]['services'][servicetype]

	# getSubItem
	########################################
	def getSubItem(self, store, item ):
		"""
		Return an item from a dict by key or the last element of a list.

		Args:
		    store (dict): the data store dictionary to search
		    item (str): optional callback item argument

		Returns:
		    value: the requested item from the store dict, or None if not found
		"""
		if type(store) is  type(dict()):
			if item not in store: return None
			else: return store[item]

		elif type(store) is  type(list()):
			ll = len(store)
			if ll > 0:
				return store[-1]

		return None

	# getDictInfoV2FromOwner
	########################################
	def getDictInfoV2FromOwner(self, hubNumber, owner):
		"""
		Look up owner info in allV2Data and return device/service context including indigoId and indigoDevice.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    owner (str): the Hue owner/device UUID string

		Returns:
		    tuple: (str resourceType, str ownerId, str rtype, dict info, int indigoIdOwner, indigo.device indigoDevice)
		"""
		if owner is None:
			return None, None, None, None, None, None

		ownerId = owner.get("rid", None)
		rtype = owner.get("rtype", None)
		if hubNumber not in self.allV2Data: return None, None, None, None, None, None
		#self.indiLOG.log(20,f"getDictInfoV2FromOwner  hubNumber:{hubNumber},  owner: {owner}")
		if rtype == "device":
			devices = self.allV2Data[hubNumber]['devices']
			#self.indiLOG.log(20,f"getDictInfoV2FromOwner in dev:  {ownerId in devices}")
			if ownerId in devices:
				indigoId =  devices[ownerId].get("indigoId",None)
				indigoDevice = self.deviceCopiesFromIndigo.get(indigoId,None)
				return "devices", ownerId, rtype, devices, indigoId, indigoDevice

		elif rtype in self.allV2Data[hubNumber]['services']:
			services = self.allV2Data[hubNumber]['services'][rtype]
			if ownerId in services:
				indigoId =  services[ownerId].get("indigoId",None)
				indigoDevice = self.deviceCopiesFromIndigo.get(indigoId,None)
				return "services", ownerId, rtype, services[ownerId], indigoId, indigoDevice

		return None, None, None, None, None, None

	# getDictV2FromOwner
	########################################
	def getDictV2FromOwner(self, info):
		"""
		Return the indigoId value from an allV2Data info dict.

		Args:
		    info (any): the info value

		Returns:
		    dict: V2 device data dict for the owner, or empty dict
		"""
		if "indigoId" not in info: return None
		return info['indigoId']

	# updateDeviceDict
	########################################
	def updateDeviceDict(self, hubNumber, deviceid, item, value ):
		"""
		Update a named field in allV2Data devices dict for a specific device ID.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    deviceid (str): the Hue device UUID string
		    item (str): optional callback item argument
		    value (any): the value to set for the device state

		Returns:
		    bool: True if successful or condition met, False otherwise
		"""
		if hubNumber not in self.allV2Data: 					 return False
		if "devices" not in self.allV2Data[hubNumber]: 			 return False
		if deviceid not in self.allV2Data[hubNumber]['devices']: return False
		self.allV2Data[hubNumber]['devices'][deviceid][item] = value
		return True

	# getDeviceDict
	########################################
	def getDeviceDict(self, hubNumber, deviceid ):
		"""
		Return the device entry dict from allV2Data for a given hub number and device ID.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    deviceid (str): the Hue device UUID string

		Returns:
		    dict: V2 device data dictionary for the given device ID
		"""
		if hubNumber not in self.allV2Data: 					 return dict()
		if "devices" not in self.allV2Data[hubNumber]: 			 return dict()
		if deviceid not in self.allV2Data[hubNumber]['devices']: return dict()
		return 													 self.allV2Data[hubNumber]['devices'][deviceid]

	# getServiceDict
	########################################
	def getServiceDict(self, hubNumber, rtype, deviceid ):
		"""
		Return the service entry dict from allV2Data for a given hub, service type, and device ID.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    rtype (str): the Hue resource type string
		    deviceid (str): the Hue device UUID string

		Returns:
		    dict: V2 service data dictionary for the given resource type and device ID
		"""
		if hubNumber not in self.allV2Data: 					 return dict()
		if "services" not in self.allV2Data[hubNumber]: 		 return dict()
		if rtype not in self.allV2Data[hubNumber]['services']: 	 return dict()
		if deviceid not in self.allV2Data[hubNumber]['services'][rtype]: return dict()
		return 													 self.allV2Data[hubNumber]['services'][rtype][deviceid]

	# getServiceDictItem
	########################################
	def getServiceDictItem(self, hubNumber, rtype, deviceid, item ):
		"""
		Return a specific item from a service dict entry in allV2Data.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    rtype (str): the Hue resource type string
		    deviceid (str): the Hue device UUID string
		    item (str): optional callback item argument

		Returns:
		    value: the requested item value from the service dictionary, or None
		"""
		try:
			if hubNumber not in self.allV2Data: 					 return ""
			if "services" not in self.allV2Data[hubNumber]: 		 return ""
			if rtype not in self.allV2Data[hubNumber]['services']: 	 return ""
			if deviceid not in self.allV2Data[hubNumber]['services'][rtype]: return ""
			return 													 self.allV2Data[hubNumber]['services'][rtype][deviceid].get(item, None)
		except:
			pass
		return dict()

	# getDeviceDictItem
	########################################
	def getDeviceDictItem(self, hubNumber, deviceid, item ):
		"""
		Return a specific item from a device dict entry in allV2Data.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    deviceid (str): the Hue device UUID string
		    item (str): optional callback item argument

		Returns:
		    value: the requested item value from the device dictionary, or None
		"""
		device = self.getDeviceDict(hubNumber, deviceid )
		if device == dict():			return None
		if item not in device: 			return None
		return 							device[item]

	# getDevicesForModelId
	########################################
	def getDevicesForModelId(self, hubNumber, modelid ):
		"""
		Return all V2 devices for a given hub that match a specified model ID.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    modelid (str): the Hue model ID string

		Returns:
		    list: list of Hue device UUIDs matching the given model ID
		"""

		if hubNumber not in self.allV2Data: 					 return dict()
		if "devices" not in self.allV2Data[hubNumber]: 			 return dict()
		#self.indiLOG.log(20,"getDevicesForModelId  model Id: {}".format(modelid))
		try:
			devices = self.allV2Data[hubNumber]['devices']
			retDict = dict()
			for deviceId in devices:
				#self.indiLOG.log(20,"getDevicesForModelId  deviceId:{}".format(deviceId))
				device = devices[deviceId]
				product_data = device.get("product_data" ,None)
				if product_data is None: continue
				if "model_id" not in product_data: continue
				if modelid == product_data['model_id']: retDict[deviceId] = devices[deviceId]
			return 	retDict
		except Exception:
			self.indiLOG.log(40,f"getDevicesForModelId", exc_info=True)


	# do motion area event setups
	########################################
	def getConvenienceAreaMotionInfo(self, hubNumber, motionAreaId):
		"""
		Return motion and sensitivity data for a convenience area motion device.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    motionAreaId (str): the Hue motion area UUID

		Returns:
		    dict: convenience area motion info dict for the given motion area
		"""
		convenience_area_motion = self.getService(hubNumber, "convenience_area_motion" )
		if convenience_area_motion == dict(): return None, None
		for dId in convenience_area_motion:
			convArea = convenience_area_motion[dId]
			#indigo.server.log(f"owner:{owner}; convArea:{convArea}")
			if "owner" in convArea:
				if convArea['owner'].get('rid',None) == motionAreaId:
					return convArea['motion'], convArea['sensitivity']
		return None, None

	# getConfigurationAreaMotionIdFromMotionAreaId
	########################################
	def getConfigurationAreaMotionIdFromMotionAreaId(self, hubNumber, motionAreaId):
		"""
		Return the indigoId and configuration ID for a motion area configuration service.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    motionAreaId (str): the Hue motion area UUID

		Returns:
		    str: the configuration area motion UUID, or None if not found
		"""
		owner = self.getServiceDictItem(hubNumber, "convenience_area_motion", motionAreaId, "owner")
		if owner is None: return None, None
		if owner['rtype'] != "motion_area_configuration": return None, None
		convId = owner['rid']
		return self.getServiceDictItem( hubNumber, "motion_area_configuration", convId, "indigoId"), convId


	# manage connects to bridge, make sure that  only one connection at a time is active
	########################################
	def setBridgeBusy(self, hubNumber, command, calledFrom=""):
		"""
		Mark a bridge connection as busy and wait for any in-progress request to finish before allowing a new one.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    command (str): the command identifier string
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""
		try:
			strc = str(command).split("//")[1]
			pos = strc.find("/")
			strc = strc[pos:]
			if hubNumber not in self.bytesSend: 
				self.bytesSend[hubNumber] = copy.deepcopy(_emptyBytesSend)
				#self.indiLOG.log(20,"setBridgeBusy ! bytesSend: {} -> {}".format(hubNumber, self.bytesSend[hubNumber]) )
			if strc not in self.bytesSend[hubNumber]['types']: 
				self.bytesSend[hubNumber]['types'][strc] =  copy.copy(_emptyBytesSendType)
				#self.indiLOG.log(20,"setBridgeBusy strc! bytesSend: {} -> {}".format(hubNumber, self.bytesSend[hubNumber]) )
			self.bytesSend[hubNumber]['types'][strc]['sendL'] += len(strc)
			self.bytesSend[hubNumber]['types'][strc]['send'] += 1
			if hubNumber not in self.bridgeBusy: # init
				self.bridgeBusy[hubNumber] = time.time()
				return

			if self.bridgeBusy[hubNumber]  == 0. : # nothing curretly active, set timer and return
				self.bridgeBusy[hubNumber] = time.time()
				return

			mxDelay = time.time() - self.bridgeBusy[hubNumber]
			if mxDelay > 5: #  something is active, check if too long:
					if mxDelay > 15:
						# the previous request has been active far longer than any normal call (well past the
						# retry ceiling) — the bridge is slow or unreachable, NOT over-polled. Abandon the wait
						# without advising the user to reduce polling (that advice would be misleading here).
						self.indiLOG.log(30, "set Bridge# {:} : previous request still active after {:.1f} secs — bridge slow or unreachable; abandoning wait.  pgm request connection:{:}".format(hubNumber, mxDelay, calledFrom ))
					else:
						self.indiLOG.log(30, "set Bridge# {:} busy,  last action active for:{:.1f} secs, cancelling wait, too long..;  pgm request connection:{:}, delay timers:{:}".format(hubNumber, mxDelay, calledFrom, self.bridgeBusy ))
						self.indiLOG.log(30, "                       !! bridge gets polled too often causing forced delays;  please reduce polling of bridge to a lower frequency in config !!")
					self.bridgeBusy[hubNumber] = time.time()
					return


			startDelay = time.time()  # now wait until previous process is finished
			for ii in range(50):
				try:	self.sleep(0.1)
				except: return

				if time.time() - startDelay  > 4.5: # wait max 4.5 secs, then
					self.indiLOG.log(30, "set Bridge#:{:} delay: cancel wait- too long, total delay={:.2f}; continue with connection pgm request connection:{}".format(hubNumber, time.time() - startDelay, calledFrom ))
					break

				if self.bridgeBusy[hubNumber] == 0.:  # ==0 was reset by previous pgm, write to plugin.log only
					if ii > 2: self.indiLOG.log(10, "set Bridge#:{:} delay: not busy anymore, total delay={:.2f}; continue with connection pgm request connection:{}".format(hubNumber, time.time() - startDelay, calledFrom ))
					break

				#if ii > 10: self.indiLOG.log(20,  "set Bridge#:{:} busy,  Nth delay:{} now delayed by:{:.3f}, pgm request connection:{}".format(hubNumber, ii, time.time() - startDelay, calledFrom ))



			self.bridgeBusy['max delay'] = max(self.bridgeBusy['max delay'] ,  time.time() - startDelay)  # remember largest delay

			if self.bridgeBusy['max delay']  > 3.5:  #  waiting to log and rest max
				self.indiLOG.log(30, "set Bridge::{} Busy,       !! bridge gets polled too often causing forced delays, max={:.1f} secs;  please reduce polling of bridge to a lower frequency in config !!".format(hubNumber, self.bridgeBusy['max delay'] ))
				self.bridgeBusy['max delay'] = 0.


			self.bridgeBusy[hubNumber] = time.time()
		except Exception:
			self.indiLOG.log(30,"", exc_info=True)
		return


	# reset bridge busy from above
	########################################
	def resetBridgeBusy(self, hubNumber, command, nchar):
		"""
		Clear the bridge busy flag and record byte counts for the completed request.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    command (str): the command identifier string
		    nchar (int): number of bytes received in the response

		Returns:
		    None
		"""
		strc = str(command)
		if strc != "":
			strc = strc.split("//")[1]
			pos = strc.find("/")
			strc = strc[pos:]
			if hubNumber not in self.bytesSend: 
				self.bytesSend[hubNumber] = copy.deepcopy(_emptyBytesSend)
				#self.indiLOG.log(20,"resetBridgeBusy ! bytesSend: {} -> {}".format(hubNumber, self.bytesSend[hubNumber]) )
			if strc not in self.bytesSend[hubNumber]['types']: 
				self.bytesSend[hubNumber]['types'][strc] = copy.copy(_emptyBytesSendType)
			self.bytesSend[hubNumber]['types'][strc]['recL'] += nchar
			self.bytesSend[hubNumber]['types'][strc]['rec'] += 1

		try:
			self.bridgeBusy[hubNumber] = 0.
		except:
			pass
		return


	# get indigo devi using dev id
	########################################
	def getIndigoDevice(self, devId, calledFrom=""):
		"""
		Return a device object, fetching from Indigo only when necessary.

		IPC is performed in two cases:
		  - the device has been marked dirty (server-computed derived states, e.g.
		    onOffState updated from brightnessLevel, must be picked up), or
		  - the device is not yet in the cache at all (first access).
		All other reads are served from the local cache at zero IPC cost.

		This is the single authoritative point for IPC fetches; _DeviceCache
		delegates here when a dirty entry is read.

		Args:
		    devId (int): the Indigo device ID
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    indigo.device: the device object, or None if not found in Indigo
		"""
		is_dirty = devId in self.deviceCopiesFromIndigo._dirty
		# Return cached copy when clean and already present — no IPC needed
		if not is_dirty and devId in self.deviceCopiesFromIndigo:
			return dict.__getitem__(self.deviceCopiesFromIndigo, devId)
		else:
			pass
			#self.indiLOG.log(20, "getIndigoDevice: devid:{} is dirty".format(devId ))
		
		# Dirty or not yet cached — fetch fresh from Indigo
		if devId not in indigo.devices:
			self.indiLOG.log(30, "getIndigoDevice: devId:{} not in indigo devices ".format(devId))
			self.deviceCopiesFromIndigo._dirty.discard(devId)   # clean up even on failure
			return None
		#self.indiLOG.log(20, "getIndigoDevice: devId:{}, called from:{}".format(devId, calledFrom))
		fresh = indigo.devices[devId]
		dict.__setitem__(self.deviceCopiesFromIndigo, devId, fresh)   # bypass __getitem__ override
		self.deviceCopiesFromIndigo._dirty.discard(devId)
		return fresh

	# getALLIndigoDevices
	########################################
	def getALLIndigoDevices(self):
		"""
		Populate deviceCopiesFromIndigo with all current plugin devices and clean up stale entries.

		Returns:
		    None
		"""
		for dev in indigo.devices.iter(self.pluginId):
			self.deviceCopiesFromIndigo[dev.id] = dev
		self.cleanUpIndigoTables()

	# cleanUpIndigoTables
	########################################
	def cleanUpIndigoTables(self):
		"""
		Remove deleted Indigo devices from deviceCopiesFromIndigo, deviceList, and serviceidToIndigoId.

		Returns:
		    None
		"""
		#self.indiLOG.log(20, "cleanUpIndigoTables: starting".format( ))

		delDev = list()
		for deviceId in self.deviceCopiesFromIndigo:
			if deviceId not in indigo.devices:
				delDev.append(deviceId)

		for deviceId in delDev:
			self.indiLOG.log(20, "cleanUpIndigoTables: removing deleted indigo devices:{} from deviceCopiesFromIndigo".format(deviceId ))
			del self.deviceCopiesFromIndigo[deviceId]

		if len(self.deviceCopiesFromIndigo) > 0:
			for deviceId in copy.copy(self.deviceList):
				if int(deviceId) not in self.deviceCopiesFromIndigo:
					self.indiLOG.log(20, "cleanUpIndigoTables: removing deleted indigo devices:{} from deviceList".format(deviceId ))
					del self.deviceList[deviceId]

		for hubNumber in self.serviceidToIndigoId:
			if not self.hubIsEnabled[hubNumber]: continue
			delDev = list()
			for uuid in self.serviceidToIndigoId[hubNumber]:
				indigoId = self.serviceidToIndigoId[hubNumber][uuid]
				if indigoId not in self.deviceCopiesFromIndigo:
					delDev.append(uuid)

			for uuid in delDev:
				self.indiLOG.log(20, "cleanUpIndigoTables: removing uuid:{} / indigo id:{} from serviceidToIndigoId".format(uuid,indigoId ))
				del self.serviceidToIndigoId[hubNumber][uuid]

	# getDT
	########################################
	def getDT(self, hubNumber, dType):
		"""
		Return True if enough time has elapsed since the last HTTP GET for the given bridge and data type.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    dType (str): the Hue device type category string

		Returns:
		    bool: True if successful or condition met, False otherwise
		"""
		if not self.hubIsEnabled[hubNumber]: return False
		if self.apiVersion[hubNumber] == "2": 
			limit = self.timeScaleFactorAPIV2
		else: 
			limit = min(499, max(0.5, self.deltaRefresh[dType] * self.timeScaleFactor))
			
		if time.time() - self.lastTimeHTTPGet[hubNumber][dType]  < limit: return False

		return True

####----------------------------- utils END ------------------------------------####


	########################################
	########## navigate Dicts END ##########
	########################################################################################################################
	########################################
	def makeV2DevicesAll(self, calledFrom=""):
		"""
		Call makeV2Devices for all enabled bridges configured for V2 API.

		Args:
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""
		for hubNumber in self.ipAddresses:
			if not self.hubIsEnabled[hubNumber]: continue
			if self.isvalidIP(self.ipAddresses[hubNumber]):
				if self.apiVersion[hubNumber] == "2":
					self.makeV2Devices(hubNumber, calledFrom="makeV2DevicesAll")
		return 

	# makeV2Devices
	########################################
	def makeV2Devices(self,hubNumber, calledFrom=""):
		"""
		Call all V2 device creation and update check methods for a single bridge.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""
		self.checkRegularV2Devices(hubNumber, calledFrom=calledFrom)
		self.checkMotionAreaEventSetup(hubNumber, calledFrom=calledFrom)
		self.checkGroupedMotionEventSetup(hubNumber, calledFrom=calledFrom)
		self.checkContactSensorSetup(hubNumber, calledFrom=calledFrom)
		return 


		# do motion area event setups

	# checkRegularV2Devices
	########################################
	def checkRegularV2Devices(self, hubNumber, calledFrom=""):
		"""
		Create or update Indigo devices for V2 lights, sensors, and groups found in allV2Data.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""
		try:
			self.createdLights = 0
			self.createdSensors = 0
			self.createdGroups = 0
			#self.indiLOG.log(20,f"checkRegularV2Devices:{hubNumber}")
			if hubNumber not in self.allV2Data: return 
			if "devices" not in self.allV2Data[hubNumber]: return 
			devices = self.allV2Data[hubNumber]['devices']
			for ownerId in  devices:
				device = devices[ownerId]

				idV1 =  str(device.get('id_v1',''))
				if "services" in device and "light" in  device['services']: 
					self.checkifcreateNewLightV2( hubNumber, device, ownerId)
				else:
					#self.indiLOG.log(20,f"checkRegularV2Devices: {hubNumber}, {idV1}  {ownerId}")
					if idV1.find('sensors') > -1:
						self.checkIfCreateNewSensorV2( hubNumber, device, ownerId)

			services = self.allV2Data[hubNumber]['services']
			for theType in  ['room','zone']:
				if theType not in services: continue
				for ownerId in services[theType]:
					service = services[theType][ownerId]
					
					idV1 =  str(service.get('id_v1',''))
					if idV1.find('groups') > -1:
						self.checkIfCreateNewGroupsV2( hubNumber, service, ownerId, theType)


				
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

		if self.createdLights > 0 or self.createdSensors > 0 or self.createdGroups > 0:
			self.indiLOG.log(30,"checkRegularV2Devices Lights  --  #of NEW Indigo devices created:{} ".format(self.createdLights))
			self.indiLOG.log(30,"checkRegularV2Devices Sensors --  #of NEW Indigo devices created:{} ".format(self.createdSensors))
			self.indiLOG.log(30,"checkRegularV2Devices Groups  --  #of NEW Indigo devices created:{} ".format(self.createdGroups))

		return
		# do motion area event setups

	# checkIfCreateNewGroupsV2
	########################################
	def checkIfCreateNewGroupsV2(self, hubNumber, hueDeviceService, ownerId , theType):
		"""		
     "room": {
        "0b608acc-efa3-44ad-b16f-0c6c2c861a26": {
          "owner": null,
          "id_v1": "/groups/9",
          "children": [ {        "rid": "07dc27de-197d-4385-babe-23b594644b62",   "rtype": "device"      }    ],
          "services": [      {        "rid": "7f066238-6e9d-4594-b30d-3c911386ed38",      "rtype": "grouped_light"     }    ],
          "metadata": {       "name": "Bathroom guest 1 VL",    "archetype": "bathroom"    },
          "type": "room"
          "indigoId": 123
        },
    "zone"{
          "owner": null,
          "id_v1": "/groups/105",
          "children": [  {  "rid": "f5a1d272-fbbc-405a-8ad9-e6020d6b159e","rtype": "light"  }          ],
          "services": [  {  "rid": "551048ed-802e-4ab1-a2a6-949960fc56d1","rtype": "grouped_light" }     ],
          "metadata": {            "name": "Fam 1 tv",            "archetype": "tv"          },
          "type": "zone",
          "indigoId": 123


		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    hueDeviceService (dict): Hue service data dict for the device
		    ownerId (str): the Hue owner device UUID
		    theType (str): the Hue device type string

		Returns:
		    None
		"""
		try:
			idv1 =  str(hueDeviceService.get('id_v1',''))
			#doPrint =  True # ownerId == "xxx0b608acc-efa3-44ad-b16f-0c6c2c861a26"
			doPrint = idv1 =='xxx/groups/99'
			theID = idv1.split('/')[-1]
			if hubNumber+"/group/"+theID in self.ignoreDevices: return 
			stateUpdateList = list()
			indigoId = hueDeviceService.get('indigoId',0)
			device = self.deviceCopiesFromIndigo.get(indigoId)
			newDevice = device is None
			updateprops = False
			#if not doPrint: return 
			if doPrint: self.indiLOG.log(20,f"checkIfCreateNewGroupsV2: {hubNumber}, indigoId:{indigoId}, newDevice:{newDevice},  ownerId:{ownerId}, theType:{theType}")
			devices = self.allV2Data[hubNumber]['devices']
			lights = self.allV2Data[hubNumber]['services']['light']
				
			children = hueDeviceService.get('children',list())
			childListLights = ""
			childListSensors = ""
			for child in children:
				if child.get('rtype','') == "device":
					rid = child.get('rid','')
					#if doPrint: self.indiLOG.log(20,f"checkIfCreateNewGroupsV2: testing  child:{child}, rid:{rid}")
					if rid in devices:
						idv =  str(devices[rid].get('id_v1',''))
						if idv.find('light') > -1:
							childListLights += idv.split('/')[-1]+","
						if idv.find('sensor') > -1:
							childListSensors += idv.split('/')[-1]+","
				if child.get('rtype','') == "light":
					rid = child.get('rid','')
					if rid in lights:
						idv =  str(lights[rid].get('id_v1',''))
						if idv.find('light') > -1:
							childListLights += idv.split('/')[-1]+","
							
			services = hueDeviceService.get('services',list())
			serviceList = []
			for service in services:
				if doPrint: self.indiLOG.log(20,f"checkIfCreateNewGroupsV2: testing  service:{service}")
				if service.get('rtype','') == "grouped_light":
					rid = service.get('rid','')
					serviceList.append(rid)
			
			if doPrint: self.indiLOG.log(20,f"checkIfCreateNewGroupsV2: {hubNumber}, idv1:{idv1}, childListLights:{childListLights}, serviceList:{serviceList}")

				
			nameOnBridge = hueDeviceService['metadata']['name']
			if newDevice:
				if doPrint: self.indiLOG.log(20,f"checkIfCreateNewGroupsV2: {hubNumber},  >>>  new Device ")
				deviceTypeId = "hueGroup"
				if doPrint: self.indiLOG.log(20,"checkIfCreateNewGroupsV2   Bridge:{:>2s}; id:{:>3s}, hueDeviceService:{:25s}  ".format(hubNumber, theID, str(hueDeviceService)[0:50]))
				name = "Hue_{}_{}_{}_{}".format(self.pluginPrefs.get('groupPrefix',kDefaultPluginPrefs['groupPrefix']), hubNumber, theID, nameOnBridge)
				devidOfExistingDevice =  self.checkifDeviceExists( name, stateToCheck="id_v1", stateValue="/groups/"+theID)
				if devidOfExistingDevice > 0:
					#self.indiLOG.log(20,"checkIfCreateNewGroupsV2   {}  already exixts, can not be re-created".format(name))
					device = self.deviceCopiesFromIndigo[devidOfExistingDevice]
					indigoId = devidOfExistingDevice

				else:
					address = ""
					props = dict()
					props['hubNumber'] = hubNumber
					props['groupId'] = theID
					props['logChanges'] = self.pluginPrefs.get('logDefaultForNewDevices', "off") == "on"
					try:
						device = indigo.device.create(		# group V2
							protocol		= indigo.kProtocol.Plugin,
							address			= address,
							name			= name,
							description		= "created by bridge scan",
							pluginId		= self.pluginId,
							deviceTypeId	= deviceTypeId,
							folder			= self.hueFolderID,
							props			= props
							)
						self.createdGroups +=1
						self.indiLOG.log(20,"checkIfCreateNewGroupsV2   created new device :{}, new service:{}".format(nameOnBridge, hueDeviceService))
						self.saveFiles(force=True)
					except Exception:
						self.indiLOG.log(40,"", exc_info=True)
						self.indiLOG.log(40,"name:{}, deviceTypeId:{}, dict:{}".format(nameOnBridge, deviceTypeId, hueDeviceService))


			hueDeviceService['indigoId'] = device.id
			serviceType = kmapdevTypeToServiceType.get(device.deviceTypeId,'light')
			stateUpdateList = self.checkIfUpdateState(device, 'serviceType', 		serviceType,	 	stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'lightIds', 			childListLights, 	stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'sensorIds', 			childListSensors, 	stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'id_v1', 				idv1, 				stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'bridge', 			hubNumber, 			stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'ownerId', 			ownerId, 				stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'type', 				theType.capitalize(),	stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'nameOnBridge', 		nameOnBridge, 			stateUpdateList=stateUpdateList)
			if doPrint: self.indiLOG.log(20,"checkIfCreateNewGroupsV2 serviceType:{}, idv1:{},  stateUpdateList:{}".format(serviceType, idv1, stateUpdateList))

			for serviceRID in serviceList:
				self.serviceidToIndigoId[hubNumber][serviceRID] = device.id

			newProps = self.validateRGBWhiteOnOffetc(device.pluginProps, deviceTypeId=device.deviceTypeId, devId=str(device.id), devName=device.name)
			if newProps != dict(device.pluginProps):
				device.replacePluginPropsOnServer(newProps)
				updateprops = True

			if updateprops or stateUpdateList != list():
				self.updateDeviceState(device, stateUpdateList, calledFrom="checkContactSensorSetup",log=False)
				self.deviceCopiesFromIndigo[device.id] = self.getIndigoDevice(device.id, calledFrom="checkIfCreateNewGroupsV2")
			
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return

	# checkifcreateNewLightV2
	########################################
	def checkifcreateNewLightV2(self, hubNumber, hueDeviceService, ownerId ):
		"""	in service / light		
			for color devices:   "color": {"xy":{"x":0.4105,"y":0.4589},"gamut":{"red":{"x":0.6915,"y":0.3083},"green":{"x":0.17,"y":0.7},"blue":{"x":0.1532,"y":0.0475}},"gamut_type":"C"}
            for color temp devs  "color_temperature": {"mirek": 443,"mirek_valid": true,"mirek_schema": {  "mirek_minimum": 153,  "mirek_maximum": 500} },
            for color dimm devs  "dimming": {"brightness": 100.0, "min_dim_level": 0.1 },
            for onoff      devs  "on": { "on": false },


		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    hueDeviceService (dict): Hue service data dict for the device
		    ownerId (str): the Hue owner device UUID

		Returns:
		    None
		"""
		try:
			idv1 = str(hueDeviceService.get("id_v1", "None"))
			theID = idv1.split('/')[-1]
			if hubNumber+"/light/"+theID in self.ignoreDevices: return 
			stateUpdateList = list()
			indigoId = hueDeviceService.get('indigoId',0)
			device = self.deviceCopiesFromIndigo.get(indigoId)
			newDevice = device is None
			updateprops = False
			doPrint =  idv1 == "xx/lights/63"
			lightServiceId = hueDeviceService['services']['light'][0]
			if doPrint: self.indiLOG.log(20,f"checkifcreateNewLightV2: {hubNumber}, indigoId:{indigoId}, newDevice:{newDevice}, lightServiceId:{lightServiceId}, ownerId:{ownerId}")
			services = self.allV2Data[hubNumber]['services']
			service = services['light']
			if lightServiceId not in service: return 	
			lightService = services['light'][lightServiceId]
			# get device type, what is supported 
			dType = 0
			HueDeviceType = ""
			if "on" in lightService: 				dType += 1
			if "dimming" in lightService: 			dType += 2
			if "color_temperature" in lightService: dType += 4
			if "color" in lightService: 			dType += 8
			if dType in [1]: 				HueDeviceType = kOnOffOnlyDeviceIDType
			elif dType in [2,3]: 			HueDeviceType = kLivingWhitesDeviceIDType
			elif dType in [4,5,6,7]: 		HueDeviceType = kAmbianceDeviceIDType
			elif dType in [8,9,10,11]: 		HueDeviceType = kLivingColorsDeviceIDType
			elif dType in [12,13,14,15]: 	HueDeviceType = kHueBulbDeviceIDType
			if dType > 7:
				gamut = lightService['color'].get('gamut_type','C')
			else:gamut = ""
			if doPrint: self.indiLOG.log(20,f"checkLightV2: idv1: {idv1}, {HueDeviceType} {hueDeviceService}")


			nameOnBridge = hueDeviceService['metadata']['name']
			productData = hueDeviceService['product_data']
			productData['HueDeviceType'] = HueDeviceType
			manufacturerName = productData.get('manufacturer_name','')
			productName = productData.get('product_name','')
			modelid = productData.get('model_id','')
			uniqueid = ""

			if theID  == "None": 
				self.indiLOG.log(20,f"checkLightV2: theID: {theID}, stop, no update for  {nameOnBridge} ")
				return 


			if newDevice:
				if doPrint: self.indiLOG.log(20,f"checkifcreateNewLightV2: {hubNumber}, indigoId:{indigoId}, new Device ")
				deviceTypeId = ""
				for typId in kmapHueTypeToIndigoDevType:
					ll = len(typId)
					if HueDeviceType[0:ll].find(typId) == 0:
						deviceTypeId = kmapHueTypeToIndigoDevType[typId][0]
						break

				if deviceTypeId == "":
					self.indiLOG.log(20,"checkifcreateNewLightV2 light  Bridge:{:>2s}; id:{:>3s}, hueDeviceService:{:25s}      not supported".format(hubNumber, theID,  str(hueDeviceService)[0:50]))
				else:
					self.indiLOG.log(20,"checkifcreateNewLightV2 light  Bridge:{:>2s}; id:{:>3s}, hueDeviceService:{:25s}  ".format(hubNumber, theID, str(hueDeviceService)[0:50]))
					name = "Hue_{}_{}_{}_{}".format(self.pluginPrefs.get('lightPrefix',kDefaultPluginPrefs['lightPrefix']), hubNumber, theID, nameOnBridge)
					devidOfExistingDevice =  self.checkifDeviceExists( name, stateToCheck="id_v1", stateValue="/lights/"+theID)
					if devidOfExistingDevice > 0:
						#self.indiLOG.log(20,"checkifcreateNewLightV2  {}  already exixts, can not be re-created".format(name))
						device = self.deviceCopiesFromIndigo[devidOfExistingDevice]
						indigoId = devidOfExistingDevice
					else:
							
						address = ""
						props = dict()
						props['hubNumber'] = hubNumber
						props['bulbId'] = theID
						props['type'] = HueDeviceType
						props['modelId'] = modelid
						props['defaultBrightness'] = "80"
						props['defaultBrightnessSource'] = "plugin"
						props['gamut'] = gamut
						props['rate'] = "0.5"
						props['noOnRampRate'] = False
						props['noOffRampRate'] = False
						props['logChanges'] = self.pluginPrefs.get('logDefaultForNewDevices', "off") == "on"
						try:
							device = indigo.device.create(		# light V2
								protocol		= indigo.kProtocol.Plugin,
								address			= address,
								name			= name,
								description		= "created by bridge scan",
								pluginId		= self.pluginId,
								deviceTypeId	= deviceTypeId,
								folder			= self.hueFolderID,
								props			= props
								)
							props = device.pluginProps
							self.serviceidToIndigoId[hubNumber][lightServiceId] = device.id
							lightService['indigoId'] = device.id
							hueDeviceService['indigoId'] = device.id
							self.createdLights +=1
							self.indiLOG.log(20,"checkifcreateNewLightV2 light  Bridge:{:>2s}; id:{:>3s}, name:{:25s}  ".format(hubNumber, theID, name))
						except Exception:
							self.indiLOG.log(40,"", exc_info=True)
							self.indiLOG.log(40,"name:{}, deviceTypeId:{}, dict:{}".format(name, deviceTypeId, hueDeviceService))

			uniqueId = ""
			online = False
			for service in hueDeviceService['services']:
				serviceId = hueDeviceService['services'][service][0]
				if service in services:
					if serviceId in services[service]:
						services[service][serviceId]['indigoId'] = device.id
						self.serviceidToIndigoId[hubNumber][serviceId] = device.id
						if service == "zigbee_connectivity":
							#if doPrint: self.indiLOG.log(20,f"checkifcreateNewLightV2: indigoId:{indigoId}, serv:{services[service][serviceId]}")
							uniqueId = services[service][serviceId]['mac_address']
							online = services[service][serviceId]['status'] == "connected"

			props = device.pluginProps
			if gamut != "" and props.get('gamut','') != gamut:
				props['gamut'] = gamut
				device.replacePluginPropsOnServer(props)

			newProps = self.validateRGBWhiteOnOffetc(device.pluginProps, deviceTypeId=device.deviceTypeId, devId=str(device.id), devName=device.name)
			if newProps != dict(device.pluginProps):
				device.replacePluginPropsOnServer(newProps)
				updateprops = True

			swUpdateID = hueDeviceService['services'].get('device_software_update',[""])[0]
			if swUpdateID in services.get('device_software_update', {}):
				upd = services['device_software_update'][swUpdateID].get('state',"no_update")
				stateUpdateList = self.checkIfUpdateState(device, 'softwareUpdate', 		upd,	 	stateUpdateList=stateUpdateList)
				
			serviceType = kmapdevTypeToServiceType.get(device.deviceTypeId,'light')
			stateUpdateList = self.checkIfUpdateState(device, 'serviceType', 		serviceType,	 	stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'productName', 		productName, 		stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'type', 				HueDeviceType, 		stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'modelId', 			modelid, 			stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'id_v1', 				idv1, 				stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'nameOnBridge', 		nameOnBridge, 		stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'bridge', 			hubNumber, 			stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'online', 			online, 			stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'uniqueId', 			uniqueId, 			stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'manufacturerName', 	manufacturerName, 	stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'ownerId', 			ownerId, 			stateUpdateList=stateUpdateList)
			stateUpdateList = self.doLightUpdate( hubNumber, device, lightService, stateUpdateList, 	doPrint=doPrint)
			
			if stateUpdateList != list():
				self.updateDeviceState(device, stateUpdateList, calledFrom="checkifcreateNewLightV2")
				
			if updateprops or stateUpdateList != list():
				self.deviceCopiesFromIndigo[device.id] = self.getIndigoDevice(device.id, calledFrom="checkifcreateNewLightV2")
			
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return

	# checkIfCreateNewSensorV2
	########################################
	def checkIfCreateNewSensorV2(self, hubNumber, hueDevice0, ownerId0 ):
		"""		
        "services": {
          "zigbee_connectivity": "3bf1fca4-5a7a-4f54-a746-ace771fdcd3c",
          "button": "48a59140-640c-4cfb-82ed-9fe2bb45f75b",
          "relative_rotary": "2ab760ec-74ac-4031-bf1e-b37e74243b3e",
          "motion": "a622f02a-9a00-4106-a896-6a31fbba4146",
          "light_level": "4555864f-48f2-4b80-95f4-0f79d8876643",
          "temperature": "614951db-7a60-4854-9bab-32da998078de",
          "device_power": "5198f0fa-13c7-4ece-ba00-97b86d29a34a",
          "device_software_update": "87f4bae4-3f20-4b4a-8f5b-fcb32db79643",
          "device": "06d27997-4921-47bc-9c35-bfb596da56d8"
        },
        "id_v1": "/sensors/187",
        "product_data": {
          "model_id": "RDM005",
          "manufacturer_name": "Signify Netherlands B.V.",
          "product_name": "Hue smart button",
          "product_archetype": "unknown_archetype",
          "certified": true,
          "software_version": "2.83.1",
          "hardware_platform_type": "100b-12b"
        },
        "metadata": {
          "name": "MB left",
          "archetype": "unknown_archetype"
        },
        "identify": {},
        "device_mode": {},
        "indigoId": 1511521549
	possible dev types:
	use kmodelIdToIndigodevTypes to map from model_id to indigo device type, can be several 
			'SML001-3': ["hueMotionSensor", "hueMotionTemperatureSensor", "hueMotionLightSensor"],  makes 3 different sensors in indigo with different sensor/xx numbers
			'RWL020': ["hueDimmerSwitch"],
			'RWL021': ["hueDimmerSwitch"],
			'RWL022': ["hueDimmerSwitch"],
			'ROM001': ["hueSmartButton"],
			'RDM005': ["hueSmartButton"],
			'ROM001': ["hueSmartButton"],
			'ZGPSWITCH': ["hueTapSwitch"]
			'SWT001': ["hueTapSwitch"],
			'RDM002': ["hueWallSwitchModule"],
			'RDM001': ["hueRotaryWallRing", "hueRotaryWallSwitches"], makes 2 different sensors in indigo with different sensor/xx numbers
			'SOC001': ["hueContactSensor"], not handled here 
			'FOHSWITCH': ["runLessWireSwitch"],
			'PTM215Z': ["runLessWireSwitch"]
			kchildToIndigoDeviceType = {
							"button":"hueRotaryWallSwitches",
							"temperature":"hueMotionTemperatureSensor",
							"light_level":"hueMotionLightSensor"
							}


		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    hueDevice0 (dict): the primary Hue device data dictionary
		    ownerId0 (str): the primary owner device UUID

		Returns:
		    None
		"""
		try:
		 
			updateprops = False
			# get device type, what is supported 
			idv1 = str(hueDevice0.get("id_v1", None))
			theID = idv1.split('/')[-1]
			if hubNumber+"/sensor/"+theID in self.ignoreDevices: return
			services = self.allV2Data[hubNumber]['services']
			doPrint =  idv1 == "/xxsensors/244"
			if idv1 == "None":
				self.indiLOG.log(20,f"checkifcreateNewSensorV2: 2 idv1: {idv1},   rejected")
				return
			modelid0 = hueDevice0['product_data'].get('model_id','')
			if type(hueDevice0) is not type(dict()): return
			if modelid0 not in kmodelIdToIndigodevTypes: return 	# unsupported / third-party sensor model
			indigoDeviceTypeId0 = kmodelIdToIndigodevTypes[modelid0][0]
			workList = [[indigoDeviceTypeId0, hueDevice0, ownerId0, ""]]
			if doPrint: self.indiLOG.log(20,f"checkifcreateNewSensorV2: 1, modelid0:{modelid0},  \nhueDevice0:{hueDevice0}, \nownerId:{ownerId0},\nworkList0:{workList}")
			master = ""
			children = list()
			for test in kmasterChild:
				if test in hueDevice0['services']:
					master = test
					children = kmasterChild[master]
					break
			if children != list():
				for child in children:
					rid = hueDevice0['services'][child][0]
					if doPrint: self.indiLOG.log(20,f"checkifcreateNewSensorV2: 2, rid:{rid}")
					indigoDeviceTypeId = kchildToIndigoDeviceType[child]
					childInfo = services[child][rid]
					workList.append([indigoDeviceTypeId, childInfo, rid, child])
				if doPrint: self.indiLOG.log(20,f"checkifcreateNewSensorV2:3  master: {master},   workList:{workList[-1]}  ")
				
			uniqueId = ""
			batteryLevel = ""
			online = False
			nameOnBridge 	= hueDevice0['metadata']['name']
			productData 	= hueDevice0['product_data']
			manufacturerName = productData.get('manufacturer_name','')
			productName 	= productData.get('product_name','')
			modelid 		= productData.get('model_id','')
			for ii in range(len(workList)):
				#if ii > 0:
				deviceTypeId 	= workList[ii][0]
				hueDevice 		= workList[ii][1]
				ownerId 		= workList[ii][2]
				childType 		= workList[ii][3]
				#if  doPrint: self.indiLOG.log(20,f"checkifcreateNewSensorV2: 4, {ii}  {childType} workList:{workList[ii]}")
				stateUpdateList = list()
				hueDeviceType 	= kmapIndigoDevTypeToSensorType.get(deviceTypeId,'none')
				indigoId 		= hueDevice.get('indigoId',0)
				device 			= self.deviceCopiesFromIndigo.get(indigoId)
				idv1 			= str(hueDevice.get("id_v1", None))
				newDevice 		= device is None
				if ii == 0:
					devP = hueDevice0["services"].get('device_power',[""])[0]
					if devP !="":
						power_state = services['device_power'][devP].get('power_state',dict())
						if  "battery_level" in power_state: 
							batteryLevel = power_state['battery_level']

				if doPrint: self.indiLOG.log(20,f"checkifcreateNewSensorV2: 5, {ii}  deviceTypeId:{deviceTypeId:20}  indigoId:{indigoId:15}  ownerId:{ownerId}")
				if newDevice:
						if 	deviceTypeId in kSwitchTypeIDs:	prefix = "switchPrefix"
						else:								prefix = "sensorPrefix"
						name = "Hue_{}_{}_{}_{}".format(self.pluginPrefs.get(prefix,kDefaultPluginPrefs[prefix]), hubNumber, theID, nameOnBridge)
						if ii > 0: name += "_"+deviceTypeId
						#if doPrint: self.indiLOG.log(20,f"checkifcreateNewSensorV2: 6, {ii} modelid:{modelid}  deviceTypeId:{deviceTypeId}  name:{nameOnBridge}  new Device ")
	
						devidOfExistingDevice =  self.checkifDeviceExists( name, stateToCheck="id_v1", stateValue=idv1)
						if devidOfExistingDevice > 0:
							#self.indiLOG.log(20,"checkifcreateNewSensorV2  {}  already exixts, can not be re-created".format(name))
							device = self.deviceCopiesFromIndigo[devidOfExistingDevice]
							indigoId = devidOfExistingDevice
	
						else:
								address = ""
								props = dict()
								props['hubNumber'] = hubNumber
								props['sensorId'] = idv1.split('/')[-1]
								props['type'] = hueDeviceType
								props['modelId'] = modelid
								props['logChanges'] = self.pluginPrefs.get('logDefaultForNewDevices', "off") == "on"
								try:
									device = indigo.device.create(		# sensor V2
										protocol		= indigo.kProtocol.Plugin,
										address			= address,
										name			= name,
										description		= "created by bridge scan",
										pluginId		= self.pluginId,
										deviceTypeId	= deviceTypeId,
										folder			= self.hueFolderID,
										props			= props
										)
									if ii == 0: self.createdSensors += 1
									self.deviceCopiesFromIndigo[device.id] = device
									stateUpdateList = self.checkIfUpdateState(device, 'productName', 		productName, 		stateUpdateList=stateUpdateList)
									stateUpdateList = self.checkIfUpdateState(device, 'manufacturerName', 	manufacturerName, 	stateUpdateList=stateUpdateList)
									stateUpdateList = self.checkIfUpdateState(device, 'type', 				hueDeviceType, 		stateUpdateList=stateUpdateList)
									stateUpdateList = self.checkIfUpdateState(device, 'modelId', 			modelid, 			stateUpdateList=stateUpdateList)
									stateUpdateList = self.checkIfUpdateState(device, 'id_v1', 				idv1, 				stateUpdateList=stateUpdateList)
									stateUpdateList = self.checkIfUpdateState(device, 'nameOnBridge', 		nameOnBridge, 		stateUpdateList=stateUpdateList)
									stateUpdateList = self.checkIfUpdateState(device, 'bridge', 			hubNumber, 			stateUpdateList=stateUpdateList)
								except Exception:
									self.indiLOG.log(40,"", exc_info=True)
									self.indiLOG.log(40,"name:{}, deviceTypeId:{}, dict:{}".format(nameOnBridge, deviceTypeId, hueDevice))


				if doPrint: self.indiLOG.log(20,f"checkifcreateNewSensorV2: 9, {ii} childType:{childType:15}  ownerId:{ownerId:30}  devid:{ device.id}  ")
				if ii == 0:
					hueDevice0['indigoId']= device.id
					for service in hueDevice['services']:
						serviceId = hueDevice['services'][service][0]
						if service in services:
							if service in kchildToIndigoDeviceType: continue
							if serviceId in services[service]:
								services[service][serviceId]['indigoId'] = device.id
								self.serviceidToIndigoId[hubNumber][serviceId] = device.id
								if service == "zigbee_connectivity":
									uniqueId = services[service][serviceId]['mac_address']
									online = services[service][serviceId]['status'] == "connected"
				else:
					self.serviceidToIndigoId[hubNumber][ownerId] = device.id
					self.allV2Data[hubNumber]['services'][childType][ownerId]['indigoId'] = device.id
				hueDevice['indigoId'] = device.id
				if batteryLevel != "":
					stateUpdateList = self.checkIfUpdateState(device, 'batteryLevel',	batteryLevel, stateUpdateList=stateUpdateList )
				serviceType = kmapdevTypeToServiceType.get(device.deviceTypeId,'light')
				stateUpdateList = self.checkIfUpdateState(device, 'serviceType', 		serviceType,	 		stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, 'online', 			online, 			stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, 'ownerId', 			ownerId, 			stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, 'uniqueId', 			uniqueId, 			stateUpdateList=stateUpdateList)

				swUpdateID = hueDevice0['services'].get('device_software_update',[""])[0]
				if swUpdateID in services['device_software_update']:
					upd = services['device_software_update'][swUpdateID].get('state',"no_update")
					stateUpdateList = self.checkIfUpdateState(device, 'softwareUpdate', 		upd,	 	stateUpdateList=stateUpdateList)

				
				newProps = self.validateRGBWhiteOnOffetc(device.pluginProps, deviceTypeId=device.deviceTypeId, devId=str(device.id), devName=device.name)
				if newProps != dict(device.pluginProps):
					device.replacePluginPropsOnServer(newProps)

				if stateUpdateList != list():
					self.updateDeviceState(device, stateUpdateList, calledFrom="checkIfCreateNewSensorV2")
					self.setlastBatteryReplaced( device, batteryLevel)

				if stateUpdateList != list():
					self.deviceCopiesFromIndigo[device.id] = self.getIndigoDevice(device.id, calledFrom="checkIfCreateNewSensorV2")
				
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return

	# checkifDeviceExists
	########################################
	def checkifDeviceExists(self, testDevice, stateToCheck="", stateValue=""):
		"""
		Return the Indigo device ID if a device exists by name or by a matching state value.

		Args:
		    testDevice (dict): the device data dict to check for existence
		    stateToCheck (str, default ""): optional device state key to match
		    stateValue (str, default ""): optional value the state must match

		Returns:
		    int: the result integer value
		"""
		try:

			if testDevice in indigo.devices:
				return indigo.devices[testDevice].id
					
			if stateToCheck == "" or stateValue == "": return 0
			
			for deviceId in self.deviceCopiesFromIndigo:
				if stateToCheck not in self.deviceCopiesFromIndigo[deviceId].states: continue
				if self.deviceCopiesFromIndigo[deviceId].states[stateToCheck] == stateValue:
					return deviceId
							
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return 0

	# checkMotionAreaEventSetupAll
	########################################
	def checkMotionAreaEventSetupAll(self, calledFrom=""):
		"""
		Call checkMotionAreaEventSetup for all enabled bridges.

		Args:
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""

		for hubNumber in self.ipAddresses:
			if not self.hubIsEnabled[hubNumber]: continue
			self.checkMotionAreaEventSetup(hubNumber, calledFrom=calledFrom)
		return

	# checkMotionAreaEventSetup
	########################################
	def checkMotionAreaEventSetup(self, hubNumber, calledFrom=""):
		"""
		Create or update Indigo devices for motion area configurations found in V2 data.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""
		try:

			if hubNumber not in self.allV2Data: return
			#indigo.server.log(f"hubNumber:{hubNumber}, checkMotionAreaEventSetup:{calledFrom}")
			addIndigoDevice = list()
			motion_area_configuration = self.getService(hubNumber, "motion_area_configuration")
			for maId in motion_area_configuration:
				if hubNumber+"/ownerId/"+maId in self.ignoreDevices: continue
				motionInfo = motion_area_configuration[maId]
				motionInfo['motion'], motionInfo['sensitivity'] = self.getConvenienceAreaMotionInfo(hubNumber, maId)
				if motionInfo['motion'] is None: continue	# no matching convenience_area_motion service

				found = 0
				for devId in self.deviceCopiesFromIndigo:
					stateUpdateList = list()
					device = self.deviceCopiesFromIndigo[devId]
					props = device.pluginProps
					stateUpdateList = list()
					if device.deviceTypeId == "hueMotionArea":
						if device.states['ownerId'] == maId:
							temp = list()
							found = devId
							motionInfo['indigoId'] =  devId
							motionInfo['id_v1'] =  "None"
							for state, hueState in [['enabled','enabled'],['nameOnBridge','name'],['health','health'],['id_v1','id_v1']]: # hue data bug: "enabled" always gives True
								if state in device.states and hueState in motionInfo:
									stateUpdateList = self.checkIfUpdateState(device, state, 		motionInfo[hueState], 		stateUpdateList=stateUpdateList)
							if "sensitivity" in device.states and "sensitivity" in motionInfo and "sensitivity" in motionInfo['sensitivity']:
								stateUpdateList = self.checkIfUpdateState(device, "sensitivity", 		motionInfo['sensitivity']['sensitivity'], 		stateUpdateList=stateUpdateList)
								if maId not in self.serviceidToIndigoId[hubNumber] or self.serviceidToIndigoId[hubNumber][maId]  !=  devId:
									self.serviceidToIndigoId[hubNumber][maId] = devId
									self.saveFileTime = ['checkMotionAreaEventSetup', time.time() + 2]

							on = True if motionInfo['motion']['motion'] else False
							stateUpdateList = self.checkIfUpdateState(device, "sensitivity", 		motionInfo['sensitivity']['sensitivity'], 		stateUpdateList=stateUpdateList)
							serviceType = kmapdevTypeToServiceType.get(device.deviceTypeId,'light')
							stateUpdateList = self.checkIfUpdateState(device, 'serviceType', 		serviceType,	 		stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'type', 		"motion",	 		stateUpdateList=stateUpdateList)

							if stateUpdateList != list():
								self.updateDeviceState(device, stateUpdateList, calledFrom="checkContactSensorSetup", log=False,
									uiImage=indigo.kStateImageSel.MotionSensorTripped if on else indigo.kStateImageSel.MotionSensor)
								self.deviceCopiesFromIndigo[device.id] = self.getIndigoDevice(device.id, calledFrom="checkMotionAreaEventSetup, update")

							break
				if found == 0:
					addIndigoDevice.append(maId)


			if self.addNewMotionAreas  and len(addIndigoDevice) > 0:
				for maId in addIndigoDevice:
					stateUpdateList = list()
					motionInfo = motion_area_configuration[maId]
					useName = motionInfo['name'].replace(" ","_")
					name = f"Hue_Area_Motion_{hubNumber}_{useName}"
					address = self.ipAddresses[hubNumber]
					props = dict()
					props['hubNumber'] = hubNumber
					props['logChanges'] = self.pluginPrefs.get('logDefaultForNewDevices', "off") == "on"
					try:
						device = indigo.device.create(		# area_Motion V2
							protocol		= indigo.kProtocol.Plugin,
							address			= address,
							name			= name,
							description		= "created by bridge scan",
							pluginId		= self.pluginId,
							deviceTypeId	= "hueMotionArea",
							folder			= self.hueFolderID,
							props			= props
							)
					except:
						self.indiLOG.log(20,f"already exists, reusing old name: {name}", exc_info=True)
						device = indigo.devices[name]
						self.markDirty(device.id)
						device = self.getIndigoDevice(device.id)

					motionInfo['indigoId'] =  device.id
					stateUpdateList = self.checkIfUpdateState(device, "bridge", 			hubNumber,						stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, "created", 			datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),			stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, "ownerId", 			maId,							stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, "enabled", 			motionInfo['enabled'],			stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, "nameOnBridge", 		motionInfo['name'],	stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, "eventNumber", 		0,								stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, "id_v1", 				'None',					stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, "sensitivity", 		motionInfo['sensitivity']['sensitivity'],								stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, "sensitivityMax", 	motionInfo['sensitivity']['sensitivity_max'],								stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, "health", 			motionInfo['health'],								stateUpdateList=stateUpdateList)
					serviceType = kmapdevTypeToServiceType.get(device.deviceTypeId,'light')
					stateUpdateList = self.checkIfUpdateState(device, 'serviceType', 		serviceType,	 		stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, 'type', 		"motion",	 		stateUpdateList=stateUpdateList)
					on = True if motionInfo['motion']['motion'] else False
					stateUpdateList = self.checkIfUpdateState(device, "onOffState", 		on,						stateUpdateList=stateUpdateList)
					self.updateDeviceState(device, stateUpdateList, calledFrom="checkContactSensorSetup", log=False,
						uiImage=indigo.kStateImageSel.MotionSensorTripped if on else indigo.kStateImageSel.MotionSensor)
					self.deviceCopiesFromIndigo[device.id] = self.getIndigoDevice(device.id, calledFrom="checkMotionAreaEventSetup, create")
					self.indiLOG.log(30,'Motion_area-- created new device: "{}"'.format(name))
					self.serviceidToIndigoId[hubNumber][maId] = device.id
					self.saveFileTime = ['checkMotionAreaEventSetup-2', time.time() + 2]

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return


	# do motion area event setups
	########################################
	def getGroupedMotionInfo(self, hubNumber, ownerId):
		"""
		Return grouped_motion service dict enriched with name, triggerId, and type from owner data.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    ownerId (str): the Hue owner device UUID

		Returns:
		    dict: grouped motion area info dict for the given owner ID
		"""
		# adding name, triggerid and rtype
		motionInfo = self.getServiceDict(hubNumber, "grouped_motion", ownerId )
		if motionInfo == dict(): return dict()
		motionInfo['name']  = None
		motionInfo['triggerId']  = None
		motionInfo['rtype']  = None
		rtype = ""
		if "owner" in motionInfo and "rtype" in motionInfo['owner'] and "rid" in motionInfo['owner']:
			rtype = motionInfo['owner']['rtype']
			if rtype != "bridge_home" or not self.ignoreBridgeHome:
				dId = motionInfo['owner']['rid']
				metadata = self.getServiceDictItem(hubNumber, rtype, dId, "metadata")
				if metadata is not None:
					motionInfo['name'] 	= metadata['name']
				else:
					motionInfo['name'] 	= rtype+ "_virtual_device"

				motionInfo['triggerId'] = dId
				motionInfo['type'] 		= rtype
		return 	motionInfo

	# checkGroupedMotionEventSetupAll
	########################################
	def checkGroupedMotionEventSetupAll(self, calledFrom=""):
		"""
		Call checkGroupedMotionEventSetup for all enabled bridges.

		Args:
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""

		for hubNumber in self.ipAddresses:
			if not self.hubIsEnabled[hubNumber]: continue
			self.checkGroupedMotionEventSetup(hubNumber, calledFrom=calledFrom)
		return

	# checkGroupedMotionEventSetup
	########################################
	def checkGroupedMotionEventSetup(self, hubNumber, calledFrom=""):
		"""
		Create or update Indigo devices for grouped motion sensors found in V2 data.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""
		try:

			if hubNumber not in self.allV2Data: return
			#indigo.server.log(f"hubNumber:{hubNumber}, checkMotionAreaEventSetup:{calledFrom}")
			addIndigoDevice = list()
			grouped_motion = self.getService(hubNumber, "grouped_motion")
			grouped_light_level_id = dict()
			for maId in grouped_motion:
				if hubNumber+"/ownerId/"+maId in self.ignoreDevices: continue
				motionInfo	= self.getGroupedMotionInfo( hubNumber, maId)
				indigoId = None

				if motionInfo.get('name') is not None:	# None = empty dict, or bridge_home while ignoreBridgeHome is set
					found = 0
					for devId in self.deviceCopiesFromIndigo:
						device = self.deviceCopiesFromIndigo[devId]
						props = device.pluginProps
						if device.deviceTypeId == "hueGroupedMotion":
							if device.states['ownerId'] == maId:
								stateUpdateList = list()
								serviceType = kmapdevTypeToServiceType.get(device.deviceTypeId,'light')
								stateUpdateList = self.checkIfUpdateState(device, 'serviceType', serviceType,					stateUpdateList=stateUpdateList)
								stateUpdateList = self.checkIfUpdateState(device, 'type', 				'grouped_motion',					stateUpdateList=stateUpdateList)
								found = devId
								motionInfo['indigoId'] =  devId
								motionInfo['id_v1'] =  "None"
								for state, hueState in [['enabled','enabled'], ['type','type'], ['nameOnBridge','name'], ['id_v1','id_v1']]: # hue data bug: "enabled" always gives True
									stateUpdateList = self.checkIfUpdateState(device, state, 			motionInfo.get(hueState),		stateUpdateList=stateUpdateList)
								#self.indiLOG.log(20,"checkGroupedMotionEventSetup -- {}, ownerId:{}  motionInfo:{} ".format(device.name, maId, motionInfo))
								if motionInfo['motion'] == {}:
									on = False
								else:
									on = True if motionInfo['motion']['motion_report']['motion'] else False
								stateUpdateList = self.checkIfUpdateState(device, 'onOffState', 		on,	stateUpdateList=stateUpdateList)
								self.serviceidToIndigoId[hubNumber][maId] = devId
								if maId not in self.serviceidToIndigoId[hubNumber] or self.serviceidToIndigoId[hubNumber][maId]  !=  devId:
									self.serviceidToIndigoId[hubNumber][maId] = devId
									self.saveFileTime = ['checkGroupedMotionEventSetup', time.time() + 2]

								if stateUpdateList != list():
									self.updateDeviceState(device, stateUpdateList, calledFrom="checkContactSensorSetup", log=False,
										uiImage=indigo.kStateImageSel.MotionSensorTripped if on else indigo.kStateImageSel.MotionSensor)
									self.deviceCopiesFromIndigo[device.id] = self.getIndigoDevice(device.id, calledFrom="checkGroupedMotionEventSetup, update")


								if "grouped_light_level" not in motionInfo:
									grouped_light_level_id[maId] = None
									roomOwner = self.getServiceDictItem(hubNumber, "grouped_motion", maId, "owner")
									if roomOwner['rtype'] == "room":
										services = self.getServiceDictItem(hubNumber, roomOwner['rtype'], roomOwner['rid'], "services")
										for service in services:
											if service['rtype'] == "grouped_light_level":
												grouped_light_level_id[maId] = service['rid']
												self.serviceidToIndigoId[hubNumber][grouped_light_level_id[maId]] = found
												motionInfo['grouped_light_level_id'] = grouped_light_level_id[maId]
												#self.indiLOG.log(20,"checkGroupedMotionEventSetup -- maId:{}  found:{}".format(maId, found))
								break

					if found == 0:
						#self.indiLOG.log(30,"checkGroupedMotionEventSetup -- maId:{} not found in indigo".format(maId))
						addIndigoDevice.append(maId)

			if self.addNewMotionAreas  and len(addIndigoDevice) > 0:
				for maId in addIndigoDevice:
					motionInfo = grouped_motion[maId]
					if motionInfo['name'] is None: continue
					useName = motionInfo['name'].replace(" ","_")
					stateUpdateList = list()

					name = f"Hue_Grouped_Motion_{hubNumber}_{useName}"
					devidOfExistingDevice =  self.checkifDeviceExists( name, stateToCheck='ownerId', stateValue=maId)
					if devidOfExistingDevice > 0:
						#self.indiLOG.log(20,"checkGroupedMotionEventSetup  {}  already exixts, can not be re-created".format(name))
						device = self.deviceCopiesFromIndigo[devidOfExistingDevice]
						indigoId = devidOfExistingDevice
					else:

						address = self.ipAddresses[hubNumber]
						props = dict()
						props['hubNumber'] = hubNumber
						props['logChanges'] = self.pluginPrefs.get('logDefaultForNewDevices', "off") == "on"
						#indigo.server.log(f"motionInfo:{motionInfo}")
						serviceType = kmapdevTypeToServiceType.get("hueGroupedMotion",'light')
						try:
							device = indigo.device.create(		#Grouped_Motion V2
								protocol		= indigo.kProtocol.Plugin,
								address			= address,
								name			= name,
								description		= "created by bridge scan",
								pluginId		= self.pluginId,
								deviceTypeId	= "hueGroupedMotion",
								folder			= self.hueFolderID,
								props			= props
								)
							motionInfo['indigoId'] =  device.id
							stateUpdateList = self.checkIfUpdateState(device, "bridge", 			hubNumber,						stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, "created", 			datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),			stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, "ownerId", 			maId,							stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, "enabled", 			motionInfo['enabled'],			stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, "nameOnBridge", 		motionInfo['name'],			stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, "eventNumber", 		0,								stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, "lightLevel", 		0,								stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'id_v1', 				'None',							stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'serviceType', 		serviceType,					stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'type', 				'grouped_motion',				stateUpdateList=stateUpdateList)
							self.saveFileTime = ['checkGroupedMotionEventSetup-2', time.time() + 2]
							self.indiLOG.log(30,'Grouped_Motion-- created new device: "{}"'.format(name))
						except Exception:
							self.indiLOG.log(40,"", exc_info=True)

					serviceType = kmapdevTypeToServiceType.get(device.deviceTypeId,'light')
					stateUpdateList = self.checkIfUpdateState(device, 'serviceType', 		serviceType,					stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, 'type', 				'grouped_motion',					stateUpdateList=stateUpdateList)
					on = True if motionInfo['motion']['motion_report']['motion'] else False
					stateUpdateList = self.checkIfUpdateState(device, 'onOffState', 		on, 	stateUpdateList=stateUpdateList)
					if stateUpdateList != list():
						self.updateDeviceState(device, stateUpdateList, calledFrom="checkContactSensorSetup", log=False,
							uiImage=indigo.kStateImageSel.MotionSensorTripped if on else indigo.kStateImageSel.MotionSensor)
					self.deviceCopiesFromIndigo[device.id] = self.getIndigoDevice(device.id, calledFrom="checkGroupedMotionEventSetup, create")
					self.serviceidToIndigoId[hubNumber][maId] = device.id

					grouped_light_level_id[maId] = None
					roomOwner = self.getServiceDictItem(hubNumber, "grouped_motion", maId, "owner")
					if roomOwner['rtype'] == "room":
						services = self.getServiceDictItem(hubNumber, roomOwner['rtype'], roomOwner['rid'], "services")
						for service in services:
							if service['rtype'] == "grouped_light_level":
								grouped_light_level_id[maId] = service['rid']
								self.serviceidToIndigoId[hubNumber][grouped_light_level_id[maId]] = device.id
								motionInfo['grouped_light_level_id'] = grouped_light_level_id[maId]
								#self.indiLOG.log(20,"checkGroupedMotionEventSetup -- maId:{}  found:{}".format(maId, found))
	
	
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return

	# checkContactSensorSetupAll
	########################################
	def checkContactSensorSetupAll(self, calledFrom=""):
		"""
		Call checkContactSensorSetup for all enabled bridges.

		Args:
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""
		#return

		for hubNumber in self.ipAddresses:
			if not self.hubIsEnabled[hubNumber]: continue
			self.checkContactSensorSetup(hubNumber, calledFrom=calledFrom)
		return

	# checkContactSensorSetup
	########################################
	def checkContactSensorSetup(self, hubNumber, calledFrom=""):
		"""
	"devices":
	{     "services": {
      	    "zigbee_connectivity": [	"5fc33d57-9ab4-4388-8e67-cd599376cf6c"          ],
     	     "contact": [            	"92ae4905-ba34-461e-8e24-cb96a80d22f8"          ],
     	     "tamper": [            	"78a4ed13-a491-4e91-8500-f4b851586e7e"          ],
     	     "device_power": [       	"35b82b97-b9e9-4e2a-8636-d77e9391b588"          ],
     	     "device_software_update": ['fc2a0b64-6748-47b4-9d95-95e444a99183"          ]
        },
        "id_v1": null,
        "product_data": { "model_id": "SOC001","manufacturer_name": "Signify Netherlands B.V.","product_name": "Hue secure contact sensor", "product_archetype": "unknown_archetype", "certified": true, "software_version": "2.67.1", "hardware_platform_type": "100b-125"        },
        "metadata": {"name": "Xx",  "archetype": "unknown_archetype"       },
        "identify": dict(),
        "device_mode": dict(),
        "indigoId": null
      }
 	"services:"
		"contact": {
			"92ae4905-ba34-461e-8e24-cb96a80d22f8": {
				owner": {"rid": "tamper",        "rtype": "device"      },
				  "id_v1": null,
				  "enabled": true,
				  "contact_report": {	"changed": "2026-02-06T15:49:41.468Z","state": "contact"				  },
				  "type": "contact"
				}
		  },

		"tamper": {
			 "78a4ed13-a491-4e91-8500-f4b851586e7e": {
				 	owner": {"rid": "8063201f-1544-44e9-a18e-45cbe22ba766",        "rtype": "device"      },
				  "id_v1": null,
				  "tamper_reports": [],
				  "type": "tamper"
			}

	   "device_power": {
			 "35b82b97-b9e9-4e2a-8636-d77e9391b588": {owner": {"rid": "8063201f-1544-44e9-a18e-45cbe22ba766",        "rtype": "device"      },
				  "id_v1": null,
				  "power_state": {	"battery_state": "normal","battery_level": 100  },
				  "type": "device_power"
			}

	   "device_software_update": {
			"fc2a0b64-6748-47b4-9d95-95e444a99183": {owner": {"rid": "8063201f-1544-44e9-a18e-45cbe22ba766",        "rtype": "device"      },
				  "id_v1": null,
				  "state": "ready_to_install",
				  "problems": [],
				  "type": "device_software_update"
			}

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""
		try:

			if hubNumber not in self.allV2Data: return
			#self.indiLOG.log(20,f"checkContactSensorSetup:  hubNumber:{hubNumber}, checkContactSensorSetup:{calledFrom}")

			modelId = "SOC001"
			contactDevices = self.getDevicesForModelId(hubNumber, modelId )
			#self.indiLOG.log(20,"checkContactSensorSetup: 0 contactDevices:{}".format(contactDevices))
			if contactDevices is dict(): return
			for ownerId in contactDevices:
				deviceFound = 0
				if hubNumber+"/ownerId/"+ownerId in self.ignoreDevices: continue
				#self.indiLOG.log(20,"checkContactSensorSetup: 0 ownerId:{}".format(ownerId))
				for deviceId in self.deviceCopiesFromIndigo:
					device = self.deviceCopiesFromIndigo[deviceId]
					if ownerId != device.states.get('ownerId',None): continue
					deviceFound = deviceId
					break

				hueDev = contactDevices[ownerId]

				#self.indiLOG.log(20,"checkContactSensorSetup:  2 ownerId :{}, deviceFound: {}; hueDev:{}".format(ownerId, deviceFound, hueDev))

				nameOnBridge 			= self.getSubItem(hueDev.get("metadata",dict()), "name")
				manufacturerName 		= self.getSubItem(hueDev.get("product_data",dict()), "manufacturer_name")
				#																					 this is the pointer in devs is a list, take firs element
				contact_report 			= self.getServiceDictItem( hubNumber, "contact", 				hueDev['services']['contact'][0],					"contact_report")
				#self.indiLOG.log(20,"checkContactSensorSetup:  getSubItem  contact_report")
				contact = self.getSubItem(contact_report, "state")
				on = contact == "contact"
				online	 				= self.getServiceDictItem( hubNumber, "zigbee_connectivity", 	hueDev['services']['zigbee_connectivity'][0], 		"status")
				enabled 				= self.getServiceDictItem( hubNumber, "contact", 				hueDev['services']['contact'][0], 					"enabled")
				device_software_update	= self.getServiceDictItem( hubNumber, "device_software_update", hueDev['services']['device_software_update'][0], 	"state")
				power_state 			= self.getServiceDictItem( hubNumber, "device_power", 			hueDev['services']['device_power'][0], 				"power_state")
				battery_level = self.getSubItem(power_state, "battery_level")
				tamper_reports 			= self.getServiceDictItem( hubNumber, "tamper", 				hueDev['services']['tamper'][0], 					"tamper_reports")
				if len(tamper_reports) == 0:
					tamper = False
				else:
					tamper = 	tamper_reports[0]['state']	!= "not_tampered"
				#self.indiLOG.log(20,"checkContactSensorSetup:  1 ownerId :{}, enabled: {}, ".format(ownerId, enabled))
				dt = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
				#self.indiLOG.log(20,"checkContactSensorSetup:  3 ownerId :{}, services: {}, ".format(ownerId, hueDev['services']))

				stateUpdateList = list()
				if deviceFound == 0:
					# make new device, get states etc
					name = "Hue_"+modelId+"_"+hubNumber+"_"+nameOnBridge
					devidOfExistingDevice =  self.checkifDeviceExists( name, stateToCheck="ownerId", stateValue=ownerId)
					if devidOfExistingDevice > 0:
						#self.indiLOG.log(20,"checkContactSensorSetup   {}  already exixts, can not be re-created".format(name)
						device = self.deviceCopiesFromIndigo[devidOfExistingDevice]
						indigoId = devidOfExistingDevice
					else:
						deviceTypeId = "hueContactSensor"
						address = ""
						props = dict()
						props['hubNumber'] = hubNumber
						props['modelId'] = modelId
						props['sensorId'] = None
						props['logChanges'] = False # self.pluginPrefs.get('logDefaultForNewDevices', "off") == "on"
						#props = self.validateDeviceConfigUi(props, deviceTypeId, 0)[1]
						try:
							device = indigo.device.create(		# hueContactSensor V2
								protocol		= indigo.kProtocol.Plugin,
								address			= address,
								name			= name,
								description		= "created by bridge scan",
								pluginId		= self.pluginId,
								deviceTypeId	= deviceTypeId,
								folder			= self.hueFolderID,
								props			= props
								)
							self.updateDeviceDict(hubNumber, ownerId, "indigoId", device.id )
							stateUpdateList = self.checkIfUpdateState(device, 'created',			dt,					stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'lastBatteryReplaced',dt , 				stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'lastUpdated',		dt,					stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'eventNumber',		0,					stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'id_v1',				"None",				stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'uniqueId',			"None in V2",		stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'type',				"contact",			stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'ownerId',			ownerId,			stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, "bridge", 			hubNumber,			stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, "modelId", 			modelId,			stateUpdateList=stateUpdateList)
							stateUpdateList = self.checkIfUpdateState(device, 'manufacturerName',	manufacturerName,	stateUpdateList=stateUpdateList)

						except Exception:
							self.indiLOG.log(40,"", exc_info=True)
							self.indiLOG.log(40,"name:{}, ".format(name))
							self.indiLOG.log(40,"existing deviceTypeId:{}, props:{}".format(device.deviceTypeId, str(device.pluginProps)))
				serviceType = kmapdevTypeToServiceType.get(device.deviceTypeId,'light')
				stateUpdateList = self.checkIfUpdateState(device, 'serviceType', 		serviceType,		stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, 'nameOnBridge',		nameOnBridge,		stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, 'contact',			contact,			stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, 'onOffState',			on, uiValue= "closed" if on else "open" ,					stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, 'tamper',				tamper,				stateUpdateList=stateUpdateList)
				#stateUpdateList = self.checkIfUpdateState(device, 'online',			online,				stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, 'enabled',			enabled,			stateUpdateList=stateUpdateList)
				self.updateDeviceState(device, stateUpdateList, calledFrom="checkContactSensorSetup",log=False)
				self.updateDeviceDict(hubNumber, ownerId, "indigoId", device.id )
				serviceId  = self.getSubItem( self.getDeviceDictItem(hubNumber, ownerId, "services" ), "contact")
				if type(serviceId) == type(list()): serviceId = serviceId[0]
				self.serviceidToIndigoId[hubNumber][serviceId] = device.id 
				self.saveFileTime = ['checkContactSensorSetup-3', time.time() + 2]
				self.deviceCopiesFromIndigo[device.id] = self.getIndigoDevice(device.id, calledFrom="autocreateNewDevicesV1, checkContactSensorSetup")


		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return



	# Get Entire Hue bridge Config
	########################################
	def getHueConfig(self,calledFrom="", autocreate=True):
		"""
		Fetch the entire Hue bridge V1 configuration and parse lights, groups, sensors, and scenes.

		Args:
		    calledFrom (str, default ""): caller label used in log messages for tracing
		    autocreate (bool, default True): if True, auto-create new Indigo devices for discovered Hue devices

		Returns:
		    None
		"""
		# This method obtains the entire configuration object from the Hue bridge.  That
		#   object contains various Hue bridge settings along with every paired light,
		#   sensor device, group, scene, trigger rule, and schedule on the bridge.
		#   For this reason, this method should not be called frequently to avoid
		#   causing Hue bridge performance degredation.
		if time.time() - self.lastTimeFor['getHueConfig'] < self.deltaRefresh['getHueConfig'] : return
		self.lastTimeFor['getHueConfig'] = time.time()

		self.getALLIndigoDevices() # get copy of all hue devices ( v1 only)

		for hubNumber in self.ipAddresses:
			if not self.hubIsEnabled[hubNumber]: continue
			#
			ipAddress, hostId, errorCode = self.getadresses(hubNumber)
			if errorCode > 0:
				self.indiLOG.log(30,"bridge#{} -bad ip# {} or hostId:{}, errCode:{}".format(hubNumber, ipAddress, hostId, errorCode))
				continue
			try:
				if  not self.getDT(hubNumber, "all"): continue

				# Send the command and parse the response
				retCode, responseData, errorsDict =  self.commandToHub_HTTP(hubNumber, "")
				if not retCode:
					self.indiLOG.log(30,"bridge#{} -ip:{}, hostId:{}; data returned >{}<, errors:{}".format(hubNumber, ipAddress, hostId, responseData, errorsDict ))
					continue

				# We should have a dictionary. If so, it's a Hue configuration response.
				if isinstance(responseData, dict):

					# Load the entire configuration into one big dictionary object.
					self.allV1Data[hubNumber] = dict()
					self.allV1Data[hubNumber]['lights'] 		= responseData.get('lights', dict())
					self.allV1Data[hubNumber]['groups'] 		= responseData.get('groups', dict())
					self.allV1Data[hubNumber]['resourcelinks'] 	= responseData.get('resourcelinks', dict())
					self.allV1Data[hubNumber]['sensors'] 		= responseData.get('sensors', dict())
					self.allV1Data[hubNumber]['config'] 		= responseData.get('config', dict())
					self.allV1Data[hubNumber]['users'] 			= self.allV1Data[hubNumber]['config'].get('whitelist', dict())
					self.allV1Data[hubNumber]['scenes'] 		= responseData.get('scenes', dict())
					self.allV1Data[hubNumber]['rules'] 			= responseData.get('rules', dict())
					self.allV1Data[hubNumber]['schedules'] 		= responseData.get('schedules', dict())


					# Make sure the plugin knows it's actually paired now.
					self.paired[hubNumber] = True
					self.parseAllHueLightsDataV1()
					self.parseAllHueSensorsDataV1()
					self.parseAllHueGroupsDataV1()
					self.lastTimeHTTPGet[hubNumber]['lights'] = time.time()
					self.lastTimeHTTPGet[hubNumber]['sensors'] = time.time()
					self.lastTimeHTTPGet[hubNumber]['groups'] = time.time()
					self.lastTimeHTTPGet[hubNumber]['all'] = time.time()
					#self.indiLOG.log(30,"getHueConfig. parsed all data for hubNumber:{}; all:{}".format(hubNumber, self.lastTimeHTTPGet[hubNumber]['all']))

				elif isinstance(responseData, list):
					# Get the first item
					firstResponseItem = responseData[0]

					# Did we get an error?
					errorDict = firstResponseItem.get('error', None)
					if errorDict is not None:

						errorCode = errorDict.get('type', None)

						# Is this a link button not pressed error?
						if errorCode == 1:
							self.doErrorLog("getHueConfig: Not paired with the Hue bridge. Press the middle button on the Hue bridge, then press the Pair Now button in the Hue Lights Configuration window (Plugins menu).")
						# Remember the error.
							self.paired[hubNumber] = False

						else:
							self.doErrorLog("Error #{} from Hue bridge when getting the Hue bridge configuration. Description is \"{}\"." .format(errorCode, errorDict.get('description', "(no description")))
							self.paired[hubNumber] = False

			except Exception:
				self.indiLOG.log(30,"Unable to obtain the configuration from the Hue bridge.{}".format(hubNumber), exc_info=True)


			self.checkIfnewDevices()

		self._buildId_v1Index()   # rebuild O(1) id_v1 reverse-lookup after full poll
		return

	# checkIfnewDevices
	########################################
	def checkIfnewDevices(self, calledFrom=""):
		"""
		Auto-create new Indigo devices from Hue bridge data if the auto-create preference is enabled.

		Args:
		    calledFrom (str, default ""): caller label used in log messages for tracing

		Returns:
		    None
		"""
		try:
			# V2 bridge data is required even when automatic Indigo device creation is disabled.
			self.fillAllDataV2()  # read all v2 data from bridge
			if not  self.pluginPrefs.get('autoCreatedNewDevices', kDefaultPluginPrefs['autoCreatedNewDevices']): return
			valuesDict = dict()
			valuesDict['hueFolderName'] = ''
			updateDevices = {'lights':'createLights','sensors':'createSensors','groups':'createGroups'}
			for dType in updateDevices:
				valuesDict[updateDevices[dType]] = True
			#self.indiLOG.log(20,"checkIfnewDevices: called From:{}".format(calledFrom))
			self.autocreateNewDevicesV1(valuesDict,"background")

			self.checkIfBridgeUpdates()
			
			#self.saveFiles(force=True)
			# only check in xx secs again:
			self.doAutoCreateNow = time.time() + 100
		except Exception:
			self.indiLOG.log(30,"Unable to obtain the configuration from the Hue bridge.", exc_info=True)

	# testIfUpdateTypes
	########################################
	def testIfUpdateTypes(self):
		"""
		Fetch fresh sensor, light, and group data if their respective intervals have elapsed.

		Returns:
		    None
		"""
		if self.getFreshDataHTTPV1forType("sensors"):
			self.parseAllHueSensorsDataV1()

		if self.getFreshDataHTTPV1forType("lights"):
			self.parseAllHueLightsDataV1()

		if self.getFreshDataHTTPV1forType("groups"):
			self.parseAllHueGroupsDataV1()


	# Update Groups List
	########################################
	def updateGroupsList(self):
		"""
		Fetch fresh groups data from the Hue bridge via getFreshDataHTTPV1forType.

		Returns:
		    None
		"""
		self.getFreshDataHTTPV1forType("groups")


	# Update Groups List
	########################################
	def updateLightsList(self):
		"""
		Fetch fresh lights data from the Hue bridge via getFreshDataHTTPV1forType.

		Returns:
		    None
		"""
		self.getFreshDataHTTPV1forType("lights")

	# updateSensorsList
	########################################
	def updateSensorsList(self):
		"""
		Fetch fresh sensors data from the Hue bridge via getFreshDataHTTPV1forType.

		Returns:
		    None
		"""
		self.getFreshDataHTTPV1forType("sensors")


	# Update the types  List
	########################################
	def getFreshDataHTTPV1forType(self, theType, force=False):
		"""
		Fetch fresh data for a given V1 API type (lights/sensors/groups) from all enabled bridges.

		Args:
		    theType (str): the Hue device type string
		    force (bool, default False): if True, bypass timing throttles and force the operation

		Returns:
		    bool: True if successful or condition met, False otherwise
		"""
		if self.decideMyLog("Starting"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting update {} List.".format(theType))
		#
		lastCount = dict()
		hubNumber = "undefined"
		errorDict = dict()
		newStuff = False
		try:
			for hubNumber in self.ipAddresses:
				if not self.hubIsEnabled[hubNumber]: continue

				if not force and  not self.getDT(hubNumber, theType): continue
				if self.apiVersion.get(hubNumber,"1") == "2": continue

				#if hubNumber == "1": self.indiLOG.log(30,"getFreshDataHTTPV1forType  v1 hubNumber:{} dt:{:3.1f}, factor:{}, limit:{:3.1f}  type:{}.  lasttime:{:.0f} ".format(hubNumber, dt, factor, limit , theType, self.lastTimeHTTPGet['1'][theType]) )

				newStuff = True
				#if theType =="lights": self.indiLOG.log(20,"Starting update hubNumber:{} dt:{:3.1f}, factor:{}, limit:{:3.1f}  type:{}. lights:{:.0f}, action".format(hubNumber, dt, factor, limit , theType, self.lastTimeHTTPGet['1'][theType]-time.time() ))

				# Sanity check for an IP address
				ipAddress, hostId, errorCode = self.getadresses(hubNumber)
				if errorCode > 0: return False

				# Remember the current number of Hue groups to see if new ones have been added.
				if hubNumber not in self.allV1Data:
					self.allV1Data[hubNumber] = {theType:dict()}
				if theType not in self.allV1Data[hubNumber]:
					self.allV1Data[hubNumber][theType] = dict()

				lastCount[hubNumber] = len(self.allV1Data[hubNumber][theType])

				try:
					retCode, responseData, errorsDict =  self.commandToHub_HTTP( hubNumber, theType)
					if not retCode:
						self.doErrorLog("Error #{} from Hue bridge#{} when loading available {}. Description is \"{}\".".format(errorCode, hubNumber, theType, errorDict.get('description', "(no description)")))
						self.paired[hubNumber] = False
						return False

					# We should have a dictionary. If so, it's a group list
					if isinstance(responseData, dict):
						if self.decideMyLog("ReadFromBridge"): self.indiLOG.log(10,"Loaded {} list - {}".format(theType, json.dumps(responseData, sort_keys=True, indent=2)) )
						self.allV1Data[hubNumber][theType] = responseData

						# See if there are more devices now than there were last time we checked.
						if len(self.allV1Data[hubNumber][theType]) > lastCount[hubNumber] and lastCount[hubNumber] != 0:
							if self.pluginPrefs.get('autoCreatedNewDevices', kDefaultPluginPrefs['autoCreatedNewDevices']):
								self.doAutoCreateNow = time.time() + 20
						# Make sure the plugin knows it's actually paired now.
						self.paired[hubNumber] = True

					elif isinstance(responseData, list):
						# Get the first item
						firstResponseItem = responseData[0]

						# Did we get an error?
						errorDict = firstResponseItem.get('error', None)
						if errorDict is not None:

							errorCode = errorDict.get('type', None)

							# Is this a link button not pressed error?
							if errorCode == 1:
								self.doErrorLog("update{}List: Not paired with the Hue bridge#{}. Press the middle button on the Hue bridge, then press the Pair Now button in the Hue Lights Configuration window (Plugins menu).".format(theType, hubNumber))
								self.paired[hubNumber] = False

							else:
								self.doErrorLog("Error #{} from Hue bridge#{} when loading available {}. Description is \"{}\".".format(errorCode, hubNumber, theType, errorDict.get('description', "(no description)")))
								self.paired[hubNumber] = False

				except requests.exceptions.Timeout:
					self.doErrorLog("Failed to load {} list from the Hue bridge#{} at {} after {} seconds - check settings and retry.".format(theType, hubNumber, ipAddress, kTimeout))

				except requests.exceptions.ConnectionError:
					self.doErrorLog("Failed to connect to the Hue bridge#{} at {}. - Check that the bridge is connected, turned on and the network settings are correct.".format(hubNumber, ipAddress))
					return False

				except Exception:
					self.indiLOG.log(40,"Unable to obtain list from the bridge# {}".format(hubNumber), exc_info=True)
		except Exception as e:
			if str(e).find('changed size') ==-1:# in case hub was added / removed in config, skip error message
				self.indiLOG.log(40,"Unable to obtain list from the bridge# {}".format(hubNumber), exc_info=True)
		return newStuff


	# Parse All Hue Lights Data
	########################################
	def parseAllHueLightsDataV1(self):
		"""
		Iterate all light Indigo devices and update their states from allV1Data bridge data.

		Returns:
		    None
		"""
		#self.indiLOG.log(30,"parseAllHueLightsData:  start ")

		# Iterate through all the Indigo devices and look for Hue light changes in the
		#   lights that changed, then update the Indigo device states and properties
		#   as needed.  This method does no actual Hue bridge communication.  It just updates
		#   Indigo devices with information already obtained through the use of the
		#   self.allV1Data.

		try:
			if self.decideMyLog("UpdateIndigoDevices"):
				for hubNumber in self.allV1Data:
					if not self.hubIsEnabled[hubNumber]: continue
					if "lights" not in self.allV1Data[hubNumber]: continue
					self.indiLOG.log(10,"parseAllHueLightsData: on Bridge#:{} There are {} lights on the Hue bridge.".format(hubNumber, len(self.allV1Data[hubNumber]['lights'] )))


			hubExecuted = dict()
			for deviceId in self.deviceCopiesFromIndigo:
				if deviceId not in self.deviceList: continue
				if self.deviceList[deviceId].get('typeId','') not in kLightDeviceTypeIDs: continue
				if deviceId not in indigo.devices:
					del self.deviceList[deviceId]
					continue
				device = self.deviceCopiesFromIndigo[deviceId]
				pluginProps = device.pluginProps
				if device.deviceTypeId in kLightDeviceTypeIDs:
					hubNumber =  device.states.get("bridge","")
					if hubNumber == "":
						if time.time() - self.lastReminderHubNumberNotPresent > 100:
							self.indiLOG.log(30,"parseAllHueLightsData device>{}< id:{} not properly setup, please select bridge# in device edit".format(device.name, deviceId))
						self.lastReminderHubNumberNotPresent = time.time()
						continue

					if  not self.getDT(hubNumber, "lights"): continue
					hubExecuted[hubNumber] = True
					if hubNumber not in self.allV1Data:
						if time.time() - self.lastReminderHubNumberNotPresent > 100:
							#####  self.indiLOG.log(30,"parseAllHueLightsData bridge#:{} not in hue Bridge data".format(hubNumber))
							self.lastReminderHubNumberNotPresent = time.time()
						continue
					if self.apiVersion.get(hubNumber,"1") == "2": continue
					if "lights" in self.allV1Data[hubNumber]:
						if device.pluginProps['bulbId'] in self.allV1Data[hubNumber]['lights']:
							self.parseOneHueLightDataV1(self.allV1Data[hubNumber]['lights'][device.pluginProps['bulbId']], device, hubNumber )
			for hubNumber in hubExecuted:
				self.lastTimeHTTPGet[hubNumber]['lights'] = time.time()

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Parse One Hue Light Data
	########################################
	def parseOneHueLightDataV1(self, bulb, device, hubNumber):
		"""
		Parse one light's bridge data dict and update all corresponding Indigo device states.

		Args:
		    bulb (dict): the Hue light/bulb data dictionary from the bridge
		    device (indigo.device): the Indigo device object being acted upon
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')

		Returns:
		    None
		"""


		## if self.decideMyLog("Starting"): self.indiLOG.log(10,"Starting parseOneHueLightDataV1.")

		# Take the bulb passed to this method, look up the data already obtained from the Hue bridge
		# and parse the bridge data for this bulb, making changes to the Indigo device as needed.
		deviceId = "no set"
		devName = "not set"
		hue = ""
		saturation = ""
		colorMode = ""
		colorTemp = ""

		try:
			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:
				sendLog = 20
				self.indiLOG.log(sendLog, "Tracking:{}".format(bulb) )
			else: 	sendLog = self.sendDeviceUpdatesTo

			check = self.apiVersion.get(hubNumber,"1") == "2"
			if logChanges:		self.indiLOG.log(20,f"parseOneHueLightDataV1  hubNumber{hubNumber} -> {self.apiVersion}, {check} ")

			if self.apiVersion.get(hubNumber,"1") == "2": return

			deviceId = device.id
			devName = device.name
			stateUpdateList= list()


			# Separate out the specific Hue bulb data.
			# Data common to all device types...
			#   Value assignments.
			if "state" in bulb:
				if "bri" in bulb['state']:
					brightness 			= bulb['state'].get('bri', 0)
				else:
					brightness = -1
				online 				= bulb['state'].get('reachable', False)
				if not online:
					if device.states['online']:
						self.updateDeviceState(device, 'online', online)
					device.setErrorStateOnServer("disconnected")
					return
					#self.indiLOG.log(20, " dev :{} not online , icon:{}".format(devName, icon))
				else:
					device.setErrorStateOnServer(None)
				onState 			= bulb['state'].get('on', False)
				if device.onState != onState:
					if logChanges: self.indiLOG.log(sendLog, "Updated:  {:42s}  to {}".format(device.name, "on" if onState else "off"))
				stateUpdateList = self.checkIfUpdateState(device, 'onOffState', onState, stateUpdateList=stateUpdateList)


				stateUpdateList = self.checkIfUpdateState(device, 'online', True,  stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, 'effect', bulb['state'].get('effect', "none"), stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(device, 'alertMode', bulb['state'].get('alert', ""), stateUpdateList=stateUpdateList)

			# Update the error state if needed.
			else:
				brightness			= 0
				onState 			=  False

			brightnessLevel 		= int(round(brightness / self.rgbmaxAPi1 *100.))
			if brightnessLevel == 0 and brightness > 0:
				brightnessLevel = 1

			nameOnBridge 			= bulb.get('name', "no name")
			modelId 				= bulb.get('modelid', "")
			manufacturerName 		= bulb.get('manufacturername', "")
			swVersion 				= bulb.get('swversion', "")
			dType 					= bulb.get('type', "")
			uniqueId 				= bulb.get('uniqueid', "")

			serviceType = kmapdevTypeToServiceType.get(device.deviceTypeId,'light')
			stateUpdateList = self.checkIfUpdateState(device, 'serviceType', 		serviceType,	 		stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'nameOnBridge', nameOnBridge, stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(device, 'uniqueId', uniqueId, stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'swVersion', swVersion, stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'manufacturerName', manufacturerName, stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'type', dType, stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'modelId', modelId, stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'brightness_on', brightness, stateUpdateList=stateUpdateList)

			if logChanges: self.indiLOG.log(20, " dev :{} bulb:{}".format(devName, bulb))

			#   Update Indigo states and properties common to all Hue devices.
			tempProps = device.pluginProps
			# -- All devices except for On/Off Only devices --

			# Update the manufacturer name.
			if manufacturerName != device.pluginProps.get('manufacturerName', ""):
				tempProps['manufacturerName'] = manufacturerName
			# Update the software version for the device on the Hue bridge.
			if swVersion != device.pluginProps.get('swVersion', ""):
				tempProps['swVersion'] = swVersion
			# Update the type as defined by Hue.
			if dType != device.pluginProps.get('type', ""):
				tempProps['type'] = dType
			# Update the unique ID (MAC address) of the Hue device.
			if uniqueId != device.pluginProps.get('uniqueId', ""):
				tempProps['uniqueId'] = uniqueId
			# If there were property changes, update the device.
			if tempProps != device.pluginProps:
				self.updateDeviceProps(device, tempProps)

			# Device-type-specific data...

			# -- "Extended color light" --
			if dType == kHueBulbDeviceIDType:
				if logChanges: self.indiLOG.log(20, " into {}".format(kHueBulbDeviceIDType))
				if 'brightnessLevel' not in device.states:
					self.doErrorLog("Device \"{}\" does not have state \"brightnessLevel\"".format(device.name), level=30)
					return
				#   Value assignment.  (Using the get() method to avoid KeyErrors).
				hue = bulb['state'].get('hue', 0)
				saturation = bulb['state'].get('sat', 0)
				colorX = bulb['state'].get('xy', [0.0,0.0])[0]
				colorY = bulb['state'].get('xy', [0.0,0.0])[1]
				colorRed = 255		# Initialize for later
				colorGreen = 255	# Initialize for later
				colorBlue = 255		# Initialize for later
				colorTemp = bulb['state'].get('ct', 0)
				colorMode = bulb['state'].get('colormode', "ct")

				#   Value manipulation.
				# Convert from HSB to RGB, scaling the hue and saturation values appropriately.
				if(hue == 0 and saturation == 0 and (colorX > 0 or colorY > 0)) or colorMode == "xy":
						colorX = max(0.00001, colorX)
						colorY = max(0.00001, colorY)
						xyY = xyYColor(colorX, colorY, brightness / 255.0)
						rgb = xyY.convert_to('rgb')
						# Let's also convert the xyY color to HSB so that related device states in Indigo are updated correctly.
						hsb = xyY.convert_to('hsv')
						hue = int(round(hsb.hsv_h * 182.0))
						saturation = int(round(hsb.hsv_s * 255.0))
				else:
						hsb = HSVColor(hue / 182.0416666668, saturation / 255.0, brightness / 255.0)
						rgb = hsb.convert_to('rgb')
				#hsb = HSVColor(hue / 182.0, saturation / 255.0, brightness / 255.0)
				#rgb = hsb.convert_to('rgb', rgb_type='wide_gamut_rgb')
				# RGB values will have a range of 0 to 255.
				colorRed 	= int(rgb.rgb_r*self.rgbIndigoMax / self.rgbmaxAPi1 + 0.5)
				colorGreen 	= int(rgb.rgb_g*self.rgbIndigoMax / self.rgbmaxAPi1 + 0.5)
				colorBlue 	= int(rgb.rgb_b*self.rgbIndigoMax / self.rgbmaxAPi1 + 0.5)
				# Convert saturation from 0-255 scale to 0-100 scale.
				saturation = int(round(saturation * 100.0 / 255.0))
				# Convert hue from 0-65535 scale to 0-360 scale.

				# do a check for hue
				hue = self.normalizeHue(hue, device)
				# Must first test color temp value. If it's zero, the formula throws a divide by zero execption.
				if colorTemp > 0:
					# Converting from mireds to Kelvin.
					colorTemp = int(round(1000000.0/colorTemp))
				else:
					colorTemp = 0


				if str(onState) == "False":
					colorRed = 0
					colorGreen = 0
					colorBlue = 0
					brightnessLevel = 0


				# Update the Indigo device if the Hue device is on.
				if str(onState) in ['True', 'False']:
					# Update the brightness level if it's different.

					if device.states['brightnessLevel'] != brightnessLevel:
						if logChanges: self.indiLOG.log(sendLog, "Updated:  {:42s}  to {}".format(device.name, brightnessLevel))

					stateUpdateList = self.checkIfUpdateState(device , 'brightnessLevel', brightnessLevel, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'hue', hue, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'saturation', saturation, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorX', colorX, decimalPlaces=4, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorY', colorY, decimalPlaces=4, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorRed', colorRed, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorGreen', colorGreen, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorBlue', colorBlue, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorTemp', colorTemp, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorMode', colorMode, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'whiteLevel', 100 - saturation, uiValue="{}".format(int(100 - saturation)), stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'whiteTemperature', colorTemp, uiValue="{}".format(int(colorTemp)), stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'redLevel', int(round(colorRed )),     uiValue="{}".format(int(round(colorRed ))), stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'greenLevel', int(round(colorGreen )), uiValue="{}".format(int(round(colorGreen ))), stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'blueLevel', int(round(colorBlue )),   uiValue="{}".format(int(round(colorBlue ))), stateUpdateList=stateUpdateList )

				else:
					# Unrecognized on state, but not important enough to mention in regular log.
					self.indiLOG.log(30,"Hue bulb unrecognized on state given by bridge: >{}<; not in 'True', 'False'".format(str(bulb['state']['on']) ))

				# Update any Hue Device Attribute Controller virtual dimmers associated with this bulb.
				for controlDeviceId in self.controlDeviceList:
					if controlDeviceId not in self.deviceList: continue
					if controlDeviceId not in indigo.devices:
						if logChanges: self.indiLOG.log(sendLog, " control dev id:{} not in indigo device list:{}, \ntry to restart plugin".format(controlDeviceId, self.controlDeviceList))
					else:
						controlDevice = indigo.devices[int(controlDeviceId)]
						attributeToControl = controlDevice.pluginProps.get('attributeToControl', None)
						if deviceId == int(controlDevice.pluginProps.get('bulbDeviceId', -1)): # KW changed None to -1 as int(None) does not work
							# Device has attributes controlled by a Hue Device Attribute Controler.
							#	Update the controller device based on current bulb device states.
							#	But if the control destination device is off, update the value of the
							#	controller (virtual dimmer) to 0.
							if device.onState:
								# Destination Hue Bulb device is on, update Attribute Controller brightness.
								if attributeToControl == "hue":
									# Convert hue scale from 0-360 to 0-100.
									self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(hue / 360.0 * 100.0)))
								elif attributeToControl == "saturation":
									self.updateDeviceState(controlDevice, 'brightnessLevel', saturation)
								elif attributeToControl == "colorRed":
									# Convert RGB scale from 0-255 to 0-100.
									self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorRed )))
								elif attributeToControl == "colorGreen":
									# Convert RGB scale from 0-255 to 0-100.
									self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorGreen)))
								elif attributeToControl == "colorBlue":
									# Convert RGB scale from 0-255 to 0-100.
									self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorBlue)))
								elif attributeToControl == "colorTemp":
									# Convert color temperature scale from 2000-6500 to 0-100.
									self.updateDeviceState(controlDevice, 'brightnessLevel', int(round((colorTemp - 2000.0) / 4500.0 * 100.0)))
							else:
								# Hue Device is off.  Set Attribute Controller device brightness level to 0.
								self.updateDeviceState(controlDevice, 'brightnessLevel', 0)

			# -- Ambiance -- "Color temperature light"
			elif dType == kAmbianceDeviceIDType:
				if 'brightnessLevel' not in device.states:
					self.doErrorLog("Device \"{}\" does not have state \"brightnessLevel\"".format(device.name), level=30)
					return

				#   Value assignment.  (Using the get() method to avoid KeyErrors).
				colorTemp = bulb['state'].get('ct', 0)
				colorMode = bulb['state'].get('colormode', "ct")

				#   Value manipulation.
				# Must first test color temp value. If it's zero, the formula throws a divide by zero execption.
				if colorTemp > 0:
					# Converting from mireds to Kelvin.
					colorTemp = int(round(1000000.0/colorTemp))
				else:
					colorTemp = 0


				if str(onState) == "False":
					brightnessLevel = 0

				# Update the Indigo device if the Hue device is on.
				if str(onState) in ['True', 'False']:
					if device.states['brightnessLevel'] != brightnessLevel:
						if logChanges: self.indiLOG.log(sendLog, "Updated:  {:42s}  to {}".format(device.name, brightnessLevel))
					stateUpdateList = self.checkIfUpdateState(device , 'brightnessLevel', brightnessLevel, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorTemp', colorTemp, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorMode', colorMode, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'whiteLevel', brightnessLevel, uiValue="{}".format(int(brightnessLevel)), stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'whiteTemperature', colorTemp, uiValue="{}".format(int(colorTemp)), stateUpdateList=stateUpdateList )

				else:
					# Unrecognized on state, but not important enough to mention in regular log.
					self.debugLog("Ambiance light unrecognized \"on\" state given by bridge: {}".format(bulb['state']['on']))

				# Update any Hue Device Attribute Controller virtual dimmers associated with this bulb.
				for controlDeviceId in self.controlDeviceList:
					controlDevice = indigo.devices[int(controlDeviceId)]
					attributeToControl = controlDevice.pluginProps.get('attributeToControl', None)
					if deviceId == int(controlDevice.pluginProps.get('bulbDeviceId', -1)):
						# Device has attributes controlled by a Hue Device Attribute Controler.
						#   Update the controller device based on current bulb device states.
						#   But if the control destination device is off, update the value of the
						#   controller (virtual dimmer) to 0.
						if device.onState:
							# Destination Ambiance light device is on, update Attribute Controller brightness.
							if attributeToControl == "colorTemp":
								# Convert color temperature scale from 2000-6500 to 0-100.
								self.updateDeviceState(controlDevice, 'brightnessLevel', int(round((colorTemp - 2000.0) / 4500.0 * 100.0)))
						else:
							# Hue Device is off.  Set Attribute Controller device brightness level to 0.
							self.updateDeviceState(controlDevice, 'brightnessLevel', 0)

			# -- Light Strips --Extended color light
			elif dType == kLightStripsDeviceIDType:
				if 'brightnessLevel' not in device.states:
					self.doErrorLog("Device \"{}\" does not have state \"brightnessLevel\"".format(device.name), level=30)
					return
				# Handle values common for "Color light" and "Extended color light" strips.
				if dType in ['Color light', 'Extended color light']:
					hue = bulb['state'].get('hue', 0)
					saturation = bulb['state'].get('sat', 0)
					colorX = bulb['state'].get('xy', [0.0,0.0])[0]
					colorY = bulb['state'].get('xy', [0.0,0.0])[1]
					colorMode = bulb['state'].get('colormode', "xy")
					#   Value manipulation.
					# Newer Hue bridge firmware doesn't report hue and saturation values for the original LightStrips, so
					#   if HSB values are zero but xyY values are not, use the xyY values to convert to RGB, otherwise use
					#   the HSB values.
					if hue == 0 and saturation == 0 and (colorX > 0 or colorY > 0):
						colorX = max(0.00001, colorX)
						colorY = max(0.00001, colorY)
						xyY = xyYColor(colorX, colorY, brightness / 255.0)
						rgb = xyY.convert_to('rgb')
						# Let's also convert the xyY color to HSB so that related device states in Indigo are updated correctly.
						hsb = xyY.convert_to('hsv')
						hue = int(round(hsb.hsv_h * 182.0))
						saturation = int(round(hsb.hsv_s * 255.0))
					else:
						hsb = HSVColor(hue / 182.0, saturation / 255.0, brightness / 255.0)
						rgb = hsb.convert_to('rgb')
					# RGB values will have a range of 0 to 255.
					colorRed   = int(rgb.rgb_r*self.rgbIndigoMax / self.rgbmaxAPi1 +0.5)
					colorGreen = int(rgb.rgb_g*self.rgbIndigoMax / self.rgbmaxAPi1 +0.5)
					colorBlue  = int(rgb.rgb_b*self.rgbIndigoMax / self.rgbmaxAPi1 +0.5)
					# Convert saturation from 0-255 scale to 0-100 scale.
					saturation = int(round(saturation * 100.0 / 255.0))
					# Convert hue from 0-65535 scale to 0-360 scale.
					hue = self.normalizeHue(hue, device)
				# Handle color temperature values for "Extended color light" type devices.
				if dType in ['Extended color light', 'Color temperature light']:
					colorTemp = bulb['state'].get('ct', 0)
					# Must first test color temp value. If it's zero, the formula throws a divide by zero exception.
					if colorTemp > 0:
						# Converting from mireds to Kelvin.
						colorTemp = int(round(1000000.0/colorTemp))
					else:
						colorTemp = 0
					# Set the colorMode.
					colorMode = bulb['state'].get('colormode', "ct")


				if str(onState) == "False":
					colorRed = 0
					colorGreen = 0
					colorBlue = 0
					brightnessLevel = 0

				# Update the Indigo device if the Hue device is on.
				if str(onState) in ['True', 'False']:

					if device.states['brightnessLevel'] != brightnessLevel:
						if logChanges: self.indiLOG.log(sendLog, "Updated:  {:42s}  to {}".format(device.name, brightnessLevel))
						stateUpdateList = self.checkIfUpdateState(device , 'brightnessLevel', brightnessLevel, stateUpdateList=stateUpdateList )

					if dType in ['Color light', 'Extended color light']:
						# We test to see if each device state actually exists with Light Strips because
						#   a state may not exist in the device (despite the light type).
						#
						stateUpdateList = self.checkIfUpdateState(device , 'hue', hue, stateUpdateList=stateUpdateList )
						stateUpdateList = self.checkIfUpdateState(device , 'saturation', saturation, stateUpdateList=stateUpdateList )
						stateUpdateList = self.checkIfUpdateState(device , 'colorX', colorX, decimalPlaces=4, stateUpdateList=stateUpdateList )
						stateUpdateList = self.checkIfUpdateState(device , 'colorY', colorY, decimalPlaces=4, stateUpdateList=stateUpdateList )
						stateUpdateList = self.checkIfUpdateState(device , 'colorRed', colorRed, stateUpdateList=stateUpdateList )
						stateUpdateList = self.checkIfUpdateState(device , 'colorGreen', colorGreen, stateUpdateList=stateUpdateList )
						stateUpdateList = self.checkIfUpdateState(device , 'colorBlue', colorBlue, stateUpdateList=stateUpdateList )

					if dType in ['Extended color light', 'Color temperature light']:
						stateUpdateList = self.checkIfUpdateState(device , 'colorTemp', colorTemp, stateUpdateList=stateUpdateList )

					if dType in ['Color light', 'Extended color light', 'Color temperature light']:
						stateUpdateList = self.checkIfUpdateState(device , 'colorMode', colorMode, stateUpdateList=stateUpdateList )

					### Update inherited states for Indigo 7+ devices.
					# Only for devices capabile of color temperature...
					if dType in ['Extended color light', 'Color temperature light']:
						# White Level (negative saturation, 0-100).
						stateUpdateList = self.checkIfUpdateState(device , 'whiteLevel', 100 - saturation, uiValue="{}".format(int(100 - saturation)), stateUpdateList=stateUpdateList )
						# White Temperature (0-100).
						stateUpdateList = self.checkIfUpdateState(device , 'whiteTemperature', colorTemp, uiValue="{}".format(int(colorTemp)), stateUpdateList=stateUpdateList )

					if dType in ['Color light', 'Extended color light']:
						stateUpdateList = self.checkIfUpdateState(device , 'redLevel', int(round(colorRed )), uiValue="{}".format(int(round(colorRed ))), stateUpdateList=stateUpdateList )
						stateUpdateList = self.checkIfUpdateState(device , 'greenLevel', int(round(colorGreen )), uiValue="{}".format(int(round(colorGreen ))), stateUpdateList=stateUpdateList )
						stateUpdateList = self.checkIfUpdateState(device , 'blueLevel', int(round(colorBlue )), uiValue="{}".format(int(round(colorBlue ))), stateUpdateList=stateUpdateList )

				else:
					# Unrecognized on state, but not important enough to mention in regular log.
					self.debugLog("LightStrip unrecognized on state given by bridge: {}".format(bulb['state']['on']))


				# Update any Hue Device Attribute Controller virtual dimmers associated with this bulb.
				for controlDeviceId in self.controlDeviceList:
					controlDevice = indigo.devices[int(controlDeviceId)]
					attributeToControl = controlDevice.pluginProps.get('attributeToControl', None)
					if deviceId == int(controlDevice.pluginProps.get('bulbDeviceId', -1)):
						# Device has attributes controlled by a Hue Device Attribute Controler.
						#   Update the controller device based on current bulb device states.
						#   But if the control destination device is off, update the value of the
						#   controller (virtual dimmer) to 0.
						if device.onState:
							# Destination Hue Bulb device is on, update Attribute Controller brightness.
							if attributeToControl == "hue":
								# Convert hue scale from 0-360 to 0-100.
								self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(hue / 360.0 * 100.0)))
							elif attributeToControl == "saturation":
								self.updateDeviceState(controlDevice, 'brightnessLevel', saturation)
							elif attributeToControl == "colorRed":
								# Convert RGB scale from 0-255 to 0-100.
								self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorRed )))
							elif attributeToControl == "colorGreen":
								# Convert RGB scale from 0-255 to 0-100.
								self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorGreen )))
							elif attributeToControl == "colorBlue":
								# Convert RGB scale from 0-255 to 0-100.
								self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorBlue )))
							elif attributeToControl == "colorTemp" and dType in ['Extended color light', 'Color temperature light']:
								# Convert color temperature scale from 2000-6500 to 0-100.
								self.updateDeviceState(controlDevice, 'brightnessLevel', int(round((colorTemp - 2000.0) / 4500.0 * 100.0)))
						else:
							# Hue Device is off.  Set Attribute Controller device brightness level to 0.
							self.updateDeviceState(controlDevice, 'brightnessLevel', 0)

			# -- LivingColors --
			elif dType == kLivingColorsDeviceIDType:
				if 'brightnessLevel' not in device.states:
					self.doErrorLog("Device \"{}\" does not have state \"brightnessLevel\"".format(device.name), level=30)
					return
				#   Value assignment.
				saturation = bulb['state'].get('sat', "0")
				hue = bulb['state'].get('hue', "0")
				colorX = bulb['state'].get('xy', [0,0])[0]
				colorY = bulb['state'].get('xy', [0,0])[1]
				colorRed = 255		# Initialize for later
				colorGreen = 255	# Initialize for later
				colorBlue = 255		# Initialize for later
				colorMode = bulb['state'].get('colormode', "xy")

				#   Value manipulation.
				# Convert from HSB to RGB, scaling the hue and saturation values appropriately.
				hsb = HSVColor(hue / 182.0, saturation / 255.0, brightness / 255.0)
				rgb = hsb.convert_to('rgb', rgb_type='wide_gamut_rgb')
				colorRed 	= int(rgb.rgb_r*self.rgbIndigoMax / self.rgbmaxAPi1 +0.5)
				colorGreen 	= int(rgb.rgb_g*self.rgbIndigoMax / self.rgbmaxAPi1 +0.5)
				colorBlue 	= int(rgb.rgb_b*self.rgbIndigoMax / self.rgbmaxAPi1 +0.5)
				# Convert saturation from 0-255 scale to 0-100 scale.
				saturation = int(round(saturation * 100.0 / 255.0))
				# Convert hue from 0-65535 scale to 0-360 scale.

				hue = self.normalizeHue(hue, device)

				if str(onState) == "False":
					colorRed = 0
					colorGreen = 0
					colorBlue = 0
					brightnessLevel = 0


				# Update the Indigo device if the Hue device is on.
				if str(onState) in ['True', 'False']:
					if device.states['brightnessLevel'] != brightnessLevel:
						if logChanges: self.indiLOG.log(sendLog, "Updated:  {:42s}  to {}".format(device.name, brightnessLevel))
					stateUpdateList = self.checkIfUpdateState(device , 'brightnessLevel', brightnessLevel, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'hue', hue, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'saturation', saturation, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorX', colorX, decimalPlaces=4, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorY', colorY, decimalPlaces=4, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorRed', colorRed, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorGreen', colorGreen, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorBlue', colorBlue, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'colorMode', colorMode, stateUpdateList=stateUpdateList )

					stateUpdateList = self.checkIfUpdateState(device , 'redLevel', int(round(colorRed )), uiValue="{}".format(int(round(colorRed ))), stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'greenLevel', int(round(colorGreen )), uiValue="{}".format(int(round(colorGreen ))), stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device , 'blueLevel', int(round(colorBlue )), uiValue="{}".format(int(round(colorBlue))), stateUpdateList=stateUpdateList )

				else:
					# Unrecognized on state, but not important enough to mention in regular log.
					self.debugLog("LivingColors unrecognized on state given by bridge: {}".format(bulb['state']['on']))

				# Update any Hue Device Attribute Controller virtual dimmers associated with this bulb.
				for controlDeviceId in self.controlDeviceList:
					controlDevice = indigo.devices[int(controlDeviceId)]
					attributeToControl = controlDevice.pluginProps.get('attributeToControl', None)
					if deviceId == int(controlDevice.pluginProps.get('bulbDeviceId', -1)):
						# Device has attributes controlled by a Hue Device Attribute Controler.
						#   Update the controller device based on current bulb device states.
						#   But if the control destination device is off, update the value of the
						#   controller (virtual dimmer) to 0.
						if device.onState:
							# Destination Hue Bulb device is on, update Attribute Controller brightness.
							if attributeToControl == "hue":
								# Convert hue scale from 0-360 to 0-100.
								self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(hue * 100. / 360.0)))
							elif attributeToControl == "saturation":
								self.updateDeviceState(controlDevice, 'brightnessLevel', saturation)
							elif attributeToControl == "colorRed":
								# Convert RGB scale from 0-255 to 0-100.
								self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorRed)))
							elif attributeToControl == "colorGreen":
								# Convert RGB scale from 0-255 to 0-100.
								self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorGreen)))
							elif attributeToControl == "colorBlue":
								# Convert RGB scale from 0-255 to 0-100.
								self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorBlue)))
						else:
							# Hue Device is off.  Set Attribute Controller device brightness level to 0.
							self.updateDeviceState(controlDevice, 'brightnessLevel', 0)

			# -- LivingWhites --
			elif dType == kLivingWhitesDeviceIDType:
				if 'brightnessLevel' not in device.states:
					self.doErrorLog("Device \"{}\" does not have state \"brightnessLevel\"".format(device.name), level=30)
					return
				# Update the Indigo device if the Hue device is on.
				# Update the Indigo device if the Hue device is on.
				if str(onState) == "True":
					# Update the brightness level if it's different.
					if device.states['brightnessLevel'] != brightnessLevel:
						# Log the update.
						if logChanges: self.indiLOG.log(sendLog, "Updated:  {:42s}  to {}, on".format(device.name, brightnessLevel))
						stateUpdateList = self.checkIfUpdateState(device , 'brightnessLevel', brightnessLevel, stateUpdateList=stateUpdateList )
				elif str(onState) == "False":
					# Hue device is off. Set brightness to zero.
					if device.states['brightnessLevel'] != 0:
						# Log the update.
						if logChanges: self.indiLOG.log(sendLog, "Updated:  {:42s}  to {}, off".format(device.name, brightnessLevel))
						stateUpdateList = self.checkIfUpdateState(device , 'brightnessLevel', brightnessLevel, stateUpdateList=stateUpdateList )
				else:
					# Unrecognized on state, but not important enough to mention in regular log.
					self.debugLog("LivingWhites unrecognized on state given by bridge: {}".format(bulb['state']['on']))

			# There won't any Hue Device Attribute Controller virtual dimmers associated with this bulb,
				# so we won't bother checking them.

			# -- On/Off Only Device --
			elif dType[0:len(kOnOffOnlyDeviceIDType)] == kOnOffOnlyDeviceIDType:
				pass
				# all updates done at beginning
				# There won't be any Hue Device Attribute Controller virtual dimmers associated with this device,
				# so we won't bother checking..

			else:
				# Unrecognized model ID.
				if not self.unsupportedDeviceWarned:
					self.doErrorLog("The \"{}\" device has an unrecognized model ID:{}.  Hue Lights plugin does not support this device.".format( device.name,  bulb.get('modelid', "")))
					self.unsupportedDeviceWarned = True
			# End of model ID matching if/then test.


			self.updateDeviceState(device, stateUpdateList, calledFrom="parseOneHueLightDataV1")

		except Exception:
			self.indiLOG.log(40,"for devId:{}; devName:{}".format(deviceId, devName), exc_info=True)

		return


	# Parse All Hue Groups Data
	########################################
	def parseAllHueGroupsDataV1(self):
		"""
		Iterate all group Indigo devices and update their states from allV1Data bridge data.

		Returns:
		    None
		"""
		#self.indiLOG.log(30,"parseAllHueGroupsDataV1:  start ")

		# Iterate through all the Indigo devices and look for Hue group changes in the
		#   groups  that changed, then update the Indigo device states and properties
		#   as needed.  This method does no actual Hue bridge communication.  It just updates
		#   Indigo devices with information already obtained through the use of the
		#   self.updateGroupsList.

		# Start going through all the devices in the self.deviceList and update any Indigo
		#   devices that are controlling the Hue group devices.

		try:
			hubExecuted = dict()
			for deviceId in self.deviceCopiesFromIndigo:
				if deviceId not in self.deviceList: continue
				if self.deviceList[deviceId].get('typeId',-1) not in kGroupDeviceTypeIDs: continue
				if deviceId not in indigo.devices:
					del self.deviceList[deviceId]
					continue
				device = self.deviceCopiesFromIndigo[deviceId]
				pluginProps = device.pluginProps
				if device.deviceTypeId in kGroupDeviceTypeIDs:
					hubNumber =  device.states.get("bridge","")
					if hubNumber == "":
						self.indiLOG.log(30,"parseAllHueGroupsDataV1 device>{}< not properly setup, please select bridge# in device edit".format(device.name))
						continue
					if  not self.getDT(hubNumber, "groups"): continue
					hubExecuted[hubNumber] = True
					if hubNumber not in self.allV1Data:
						if time.time() - self.lastReminderHubNumberNotPresent > 200:
							###  self.indiLOG.log(30,"parseAllHueGroupsDataV1 bridge#:{} not in hue Bridge data".format(hubNumber))
							self.lastReminderHubNumberNotPresent = time.time()
						continue
					if self.apiVersion.get(hubNumber,"1") == "2": continue
					if "groups" in self.allV1Data[hubNumber]:
						if pluginProps['groupId'] in self.allV1Data[hubNumber]['groups']:
							self.parseOneHueGroupDataV1(self.allV1Data[hubNumber]['groups'][pluginProps['groupId']], device)

			for hubNumber in hubExecuted:
				self.lastTimeHTTPGet[hubNumber]['groups'] = time.time()

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Parse One Hue Group Data
	########################################
	def parseOneHueGroupDataV1(self, group, device):
		"""
		Parse one group's bridge data dict and update all Indigo device states for that group.

		Args:
		    group (dict): the Hue group data dictionary from the bridge
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""

		# Take the groupId and device passed to this method, look up the data already obtained from the Hue bridge
		# and parse the bridge data for this group, making changes to the Indigo device as needed.

		# Take the groupId and device passed to this method, look up the data already obtained from the Hue bridge
		# and parse the bridge data for this group, making changes to the Indigo device as needed.
		try:
			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,"Starting parseOneHueGroupDataV1.")
			if self.trackSpecificDevice == device.id:
				sendLog = 20
				self.indiLOG.log(sendLog, "Hue Groups tracking:{}".format(group) )
			else: 	sendLog = self.sendDeviceUpdatesTo

			deviceId = device.id
			stateUpdateList= list()
			# Separate out the specific Hue group data.
			stateUpdateList = self.checkIfUpdateState(device, 'lightIds', ",".join(group.get('lights', "")), stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(device, 'sensorIds', ",".join(group.get('sensors', "")), stateUpdateList=stateUpdateList )
			nameOnBridge = group.get('name', "")
			groupType = group.get('type', "")
			groupClass = group.get('class', "")
			stateUpdateList = self.checkIfUpdateState(device, 'groupClass', groupClass, stateUpdateList=stateUpdateList )
			if "action" not in group:
				self.indiLOG.log(20, "no action key in dev:{}, group:{}".format(device.id, group))
				return
			brightness = group['action'].get('bri', 0)
			onState = group['action'].get('on', False)
			allOn = group['state'].get('all_on', False)
			anyOn = group['state'].get('any_on', False)
			# Use a generic yellow hue as default if there isn't a hue.
			hue = group['action'].get('hue', 10920)
			saturation = group['action'].get('sat', 0)
			# Use a neutral colorX and Y value as default if one isn't there.
			colorX = group['action'].get('xy', [0.5128, 0.4147])[0]
			colorY = group['action'].get('xy', [0.5128, 0.4147])[1]
			colorRed = 255		# Initialize for later
			colorGreen = 255	# Initialize for later
			colorBlue = 255		# Initialize for later
			# Assign a generic 2800 K (357 mired) color temperature if one doesn't exist.
			colorTemp = group['action'].get('ct', 357)
			# Use "ct" as the color mode if one wasn't specified.
			colorMode = group['action'].get('colormode', "ct")
			# groupMemberIDs is populated a few lines down.
			groupMemberIDs = ""

			serviceType = kmapdevTypeToServiceType.get(device.deviceTypeId,'light')
			stateUpdateList = self.checkIfUpdateState(device, 'serviceType', 		serviceType,	 		stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'nameOnBridge', nameOnBridge, stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(device, 'type', groupType, stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(device, 'alertMode', group['action'].get('alert', ""), stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(device, 'effect', group['action'].get('effect', ""), stateUpdateList=stateUpdateList )


			i = 0		# To count members in group.
			for tempMemberID in group['lights']:
				if i > 0:
					groupMemberIDs = "{}, {}".format(groupMemberIDs, tempMemberID)
				else:
					groupMemberIDs = tempMemberID
				i += 1
			# Clear the "i" variable.
			del i

			#   Value manipulation.
			# Convert brightness from 0-255 range to 0-100 range.
			brightnessLevel = int(round(brightness * 100.0 / 255.0))
			# Compensate for incorrect rounding to zero if original brightness is not zero.
			if brightnessLevel == 0 and brightness > 0:
				brightnessLevel = 1

			# Convert from HSB to RGB, scaling the hue and saturation values appropriately.
			hsb = HSVColor(hue / 182.0, saturation / 255.0, brightness / 255.0)
			rgb = hsb.convert_to('rgb', rgb_type='wide_gamut_rgb')
			colorRed 	= int(rgb.rgb_r*self.rgbIndigoMax / self.rgbmaxAPi1 +0.5)
			colorGreen 	= int(rgb.rgb_g*self.rgbIndigoMax / self.rgbmaxAPi1 +0.5)
			colorBlue 	= int(rgb.rgb_b*self.rgbIndigoMax / self.rgbmaxAPi1 +0.5)
			# Convert saturation from 0-255 scale to 0-100 scale.
			saturation = int(round(saturation * 100.0 / 255.0))
			# Convert hue from 0-65535 scale to 0-360 scale.
			hue = self.normalizeHue(hue, device)
			# Must first test color temp value. If it's zero, the formula throws a divide by zero execption.
			if colorTemp > 0:
				# Converting from mireds to Kelvin.
				colorTemp = int(round(1000000.0/colorTemp))
			else:
				colorTemp = 0

			#   Update Indigo states and properties common to all Hue devices.
			tempProps = device.pluginProps
			# Update the group type.
			if groupType != tempProps.get('type', False):
				tempProps['type'] = groupType
				self.updateDeviceProps(device, tempProps)
			# Update the group class.
			if groupClass != tempProps.get('groupClass', False):
				tempProps['groupClass'] = groupClass
				self.updateDeviceProps(device, tempProps)
			# Update the allOn state of the Hue group.
			stateUpdateList = self.checkIfUpdateState(device, 'allOn', allOn, stateUpdateList=stateUpdateList )
			# Update the anyOn state.
			stateUpdateList = self.checkIfUpdateState(device, 'anyOn', anyOn, stateUpdateList=stateUpdateList )
			# Update the group member IDs.
			stateUpdateList = self.checkIfUpdateState(device, 'groupMemberIDs', groupMemberIDs, stateUpdateList=stateUpdateList )

			if str(onState) == "False":
				colorRed = 0
				colorGreen = 0
				colorBlue = 0
				brightnessLevel = 0

			# Update the Indigo device if the Hue device is on.
			if str(onState) in ['True', 'False']:
				# Update the brightness level if it's different.

				if device.states['brightnessLevel'] != brightnessLevel:
					if logChanges: self.indiLOG.log(sendLog, "Updated:  {:42s}  to {}".format(device.name, brightnessLevel))

				stateUpdateList = self.checkIfUpdateState(device , 'brightnessLevel', brightnessLevel, stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'hue', hue, stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'saturation', saturation, stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'colorX', colorX, decimalPlaces=4, stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'colorY', colorY, decimalPlaces=4, stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'colorRed', colorRed, stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'colorGreen', colorGreen, stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'colorBlue', colorBlue, stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'colorTemp', colorTemp, stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'colorMode', colorMode, stateUpdateList=stateUpdateList )

				stateUpdateList = self.checkIfUpdateState(device , 'whiteLevel', 100 - saturation, 		uiValue="{}".format( int(100 - saturation) ), 			stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'whiteTemperature', colorTemp, 		uiValue="{}".format( int(colorTemp) ), 					stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'redLevel', int(round(colorRed)), 	uiValue="{}".format( int(round(colorRed)) ), 			stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'greenLevel', int(round(colorGreen)), uiValue="{}".format( int(round(colorGreen)) ) , 		stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device , 'blueLevel', int(round(colorBlue)), 	uiValue="{}".format( int(round(colorBlue)) ), 			stateUpdateList=stateUpdateList )

			else:
				# Unrecognized on state, but not important enough to mention in regular log.
				self.debugLog("Hue group unrecognized on state given by bridge: {}".format(group['action']['on']))

			# Update any Hue Device Attribute Controller virtual dimmers associated with this group.
			for controlDeviceId in self.controlDeviceList:
				controlDevice = indigo.devices[int(controlDeviceId)]
				attributeToControl = controlDevice.pluginProps.get('attributeToControl', None)
				if deviceId == int(controlDevice.pluginProps.get('bulbDeviceId', -1)):
					# Device has attributes controlled by a Hue Device Attribute Controler.
					#   Update the controller device based on current group device states.
					#   But if the control destination device is off, update the value of the
					#   controller (virtual dimmer) to 0.
					if device.onState:
						# Destination Hue Group device is on, update Attribute Controller brightness.
						if attributeToControl == "hue":
							# Convert hue scale from 0-360 to 0-100.
							self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(hue / 360.0 * 100.0)))
						elif attributeToControl == "saturation":
							self.updateDeviceState(controlDevice, 'brightnessLevel', saturation)
						elif attributeToControl == "colorRed":
							# Convert RGB scale from 0-255 to 0-100.
							self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorRed * 100.0 / 255.0)))
						elif attributeToControl == "colorGreen":
							# Convert RGB scale from 0-255 to 0-100.
							self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorGreen * 100.0 / 255.0)))
						elif attributeToControl == "colorBlue":
							# Convert RGB scale from 0-255 to 0-100.
							self.updateDeviceState(controlDevice, 'brightnessLevel', int(round(colorBlue * 100.0 / 255.0)))
						elif attributeToControl == "colorTemp":
							# Convert color temperature scale from 2000-6500 to 0-100.
							self.updateDeviceState(controlDevice, 'brightnessLevel', int(round((colorTemp - 2000.0) / 4500.0 * 100.0)))
					else:
						# Indigo Device is off.  Set Attribute Controller device brightness level to 0.
						self.updateDeviceState(controlDevice, 'brightnessLevel', 0)
					# End if device onState is True.
				# End if this device is an the current attribute controller device.
			# End loop through attribute controller device list.
			self.updateDeviceState(device, stateUpdateList, calledFrom="parseOneHueGroupDataV1")
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Parse All Hue Sensors Data
	########################################
	def parseAllHueSensorsDataV1(self):
		"""
		Iterate all sensor Indigo devices and update their states from allV1Data bridge data.

		Returns:
		    None
		"""
		#self.indiLOG.log(30,"parseAllHueSensorsDataV1:  start ")

		# Itterate through all the Indigo devices and look for Hue sensor changes in the
		#   sensors that changed, then update the Indigo device states and properties
		#   as needed.  This method does no actual Hue bridge communication.  It just updates
		#   Indigo devices with information already obtained through the use of the

		# Start going through all the devices in the self.deviceList and update any Indigo
		#   devices that are controlling the Hue sensors devices.



		try:
			hubExecuted = dict()
			for deviceId in self.deviceCopiesFromIndigo:
				if deviceId not in self.deviceList: continue
				if self.deviceList[deviceId].get('typeId',-1) not in kSensorTypeList: continue
				if deviceId not in indigo.devices:
					del self.deviceList[deviceId]
					continue
				device = self.deviceCopiesFromIndigo[deviceId]

				#self.indiLOG.log(20,"parseAllHueSensorsDataV1  dev>{}< type:{}, devlisttype:{}".format(device.name, device.deviceTypeId, self.deviceList[deviceId]  ))
				if device.deviceTypeId in kSensorTypeList:
					hubNumber = device.states.get('bridge', "-1")
					if  not self.getDT(hubNumber, "sensors"): continue
					hubExecuted[hubNumber] = True
					if hubNumber not in self.allV1Data:
						if time.time() - self.lastReminderHubNumberNotPresent > 200:
							self.indiLOG.log(30,"parseAllHueSensorsDataV1 hubNumber:{} / dev>{}< not in dict".format(hubNumber, device.name))
							self.lastReminderHubNumberNotPresent = time.time()
						continue
					if self.apiVersion.get(hubNumber,"1") == "2": continue
					if "sensors" in self.allV1Data[hubNumber]:
						if device.pluginProps['sensorId'] in self.allV1Data[hubNumber]['sensors']:
							self.parseOneHueSensorDataV1(hubNumber, self.allV1Data[hubNumber]['sensors'][device.pluginProps['sensorId']], device)

			for hubNumber in hubExecuted:
				self.lastTimeHTTPGet[hubNumber]['sensors'] = time.time()

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return


	# Parse One Hue theDict Data
	########################################
	def parseOneHueSensorDataV1(self, hubNumber, sensor, device):
		"""
		Parse one sensor's bridge data dict and update all Indigo device states for that sensor.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    sensor (dict): the Hue sensor data dictionary from the bridge
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		sensorValue = ""
		try:
			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:
				sendLog = 20
				self.indiLOG.log(sendLog, "Hue Sensors tracking:{}".format(sensor) )
			else:
				sendLog = self.sendDeviceUpdatesTo

			if self.apiVersion.get(hubNumber,"1") == "2": return

			stateUpdateList= list()


			#if device.id == 75886730: self.indiLOG.log(20,"parseOneHueSensorDataV1:  dev>{}< type:{}, sensor:{}".format(device.name, device.deviceTypeId, sensor ))

			if "state" in sensor:
				try: 	lastUpdated = datetime.datetime.strptime(sensor['state'].get('lastupdated', ""),'%Y-%m-%dT%H:%M:%S').strftime('%Y-%m-%d %H:%M:%S')
				except:	lastUpdated = ""
			else:
				lastUpdated 	= ""

			if 'config' in sensor:
				enabledOnHub 	= sensor['config'].get('on', True)
				online 			= str(sensor['config'].get('reachable', "notSupported")) # if found it is 'True' or 'False', otherwise set to 'notSupported'
				if online == "notSupported" and enabledOnHub:
					device.setErrorStateOnServer(None)
				else:
					if online not in ['True','notSupported']:
						if device.states['online']:
							self.updateDeviceState(device, 'online', False)
						device.setErrorStateOnServer("disconnected")
						return
					elif online == "notSupported" and not enabledOnHub:
						if not device.states['online']:
							self.updateDeviceState(device, 'online', False)
						device.setErrorStateOnServer("disabled")
						return
					else:
						device.setErrorStateOnServer(None)
				stateUpdateList = self.checkIfUpdateState(device, 'online', 		True, stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device, 'ledEnabled', 	sensor['config'].get('ledindication', False), stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device, 'testMode', 		sensor['config'].get('usertest', False), stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device, 'alertMode', 		sensor['config'].get('alert', "none"), stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device, 'batteryLevel',	sensor['config'].get('battery', 0), stateUpdateList=stateUpdateList )

			else:
				enabledOnHub 	= False

			nameOnBridge 		= sensor.get('name', "")
			uniqueId 			= sensor.get('uniqueid', "")
			productId 			= sensor.get('productid', "")
			swVersion 			= sensor.get('swversion', "")
			manufacturerName 	= sensor.get('manufacturername', "")
			sensorType 			= sensor.get('type', "")
			modelId 			= sensor.get('modelid', "")
			serviceType = kmapdevTypeToServiceType.get(device.deviceTypeId,'light')
			stateUpdateList = self.checkIfUpdateState(device, 'serviceType', 		serviceType,	 		stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(device, 'nameOnBridge', 		nameOnBridge, stateUpdateList=stateUpdateList, calledFrom="parseOneHueSensorDataV1" )
			stateUpdateList = self.checkIfUpdateState(device, 'uniqueId', 			uniqueId, stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(device, 'swVersion', 			swVersion, stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(device, 'manufacturerName', 	manufacturerName, stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(device, 'type', 				sensorType, stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(device, 'modelId', 			modelId, stateUpdateList=stateUpdateList )

			tempProps = device.pluginProps
			# Update the device properties.
			tempProps['uniqueId'] = uniqueId
			tempProps['productId'] = productId
			tempProps['manufacturerName'] = manufacturerName
			tempProps['swVersion'] = swVersion
			tempProps['type'] = sensorType
			tempProps['modelId'] = modelId
			tempProps['enabledOnHub'] = enabledOnHub


			changedTimeStamp = lastUpdated != device.states['lastUpdated']




			# -- Hue Motion Sensor (Motion) --
			if device.deviceTypeId == "hueMotionSensor":
				## self.debugLog("parseOneHueSensorDataV1: Parsing Hue sensor ID %s (\"%s\")." % (device.pluginProps.get('sensorId', ""), sensor.get('name', "no name")))

				# Separate out the specific Hue sensor data.
				sensitivity = sensor['config'].get('sensitivity', 0)
				sensitivityMax = sensor['config'].get('sensitivitymax', 0)
				onStateBool = sensor['state'].get('presence', False)
				# Convert True/False onState to on/off values.  Note that the value can be None if the sensor is disabled on the bridge.
				if onStateBool:
					onState = "on"
					sensorIcon = indigo.kStateImageSel.MotionSensorTripped
					if not device.states['onOffState']:
						stateUpdateList = self.incrementEventNumber( device,  stateUpdateList)

				else:
					onState = "off"
					sensorIcon = indigo.kStateImageSel.MotionSensor


				# Update the states on the device.
				stateUpdateList = self.checkIfUpdateState(device, 'sensitivity', sensitivity, stateUpdateList=stateUpdateList )
				stateUpdateList = self.checkIfUpdateState(device, 'sensitivityMax', sensitivityMax, stateUpdateList=stateUpdateList )


				# Update the device on state.  Only update if the device is enabled on the bridge though.
				if enabledOnHub:
					# Log any change to the onState.
					if onStateBool != device.onState:
						if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  {}".format(device.name, onState))
					stateUpdateList = self.checkIfUpdateState(device, 'onOffState', onStateBool, uiImage=sensorIcon, stateUpdateList=stateUpdateList )
				# Update the error state if needed.
			# End if this is a Hue motion sensor.

			# -- Hue Motion Sensor (Temperature) --
			if device.deviceTypeId == "hueMotionTemperatureSensor":
				## self.debugLog("parseOneHueSensorDataV1: Parsing Hue sensor ID %s (\"%s\")." % (device.pluginProps.get('sensorId', ""), sensor.get('name', "no name")))

				# Separate out the specific Hue sensor data.
				temperatureRaw = sensor['state'].get('temperature', 0)

				# Get the calibration offset specified in the device settings.
				sensorOffset = device.pluginProps.get('sensorOffset', 0)
				try:
					sensorOffset = round(float(sensorOffset), 1)
				except Exception:
					# If there's any conversion error, just use a zero offset.
					sensorOffset = 0.0
				# Get the temperature scale specified in the device settings.
				temperatureScale = device.pluginProps.get('temperatureScale', "c")
				# Only perform temperature conversion calculations of the sensor is enabled on the bridge.
				if enabledOnHub:
					# Convert raw temperature reading to Celcius and apply the calibration
					# offset based on selected temperature scale.
					temperatureC = round(float(temperatureRaw / 100.0), 1)
					if temperatureScale == "c":
						temperatureC = temperatureC + sensorOffset
						temperatureF = round(float(temperatureC * 9.0 / 5.0 + 32.0 ), 1)
						temperatureC = round(temperatureC, 1)
					else:
						temperatureF = float((temperatureRaw / 100.0) * 9.0 / 5.0 + 32.0 + sensorOffset)
						temperatureC = round(float((temperatureF - 32.0) * 5.0 / 9.0), 1)
						temperatureF = round(temperatureF, 1)
					# Set the sensor value based on the device temperature scale prefs.
					if temperatureScale == "f":
						sensorValue = temperatureF
						sensorUiValue = "{} \xbaF".format(sensorValue) + ""
					else:
						sensorValue = temperatureC
						sensorUiValue = "{} \xbaC".format(sensorValue) + ""

				sensorIcon = indigo.kStateImageSel.TemperatureSensor
				sensorPrecision = 1

				# Update the states on the device.

				# Update the device sensorValue state.  Only update if the device is enabled on the bridge though.
				if enabledOnHub:
					# Log any change to the sensorValue.
					if sensorValue != device.sensorValue:
						if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  {}".format(device.name, sensorUiValue))
					stateUpdateList = self.checkIfUpdateState(device, 'temperatureC', temperatureC, decimalPlaces=sensorPrecision, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device, 'temperatureF', temperatureF, decimalPlaces=sensorPrecision, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device, 'sensorValue',  sensorValue, 	decimalPlaces=sensorPrecision,  uiValue=sensorUiValue, uiImage=sensorIcon , stateUpdateList=stateUpdateList)

			# -- Hue Motion Sensor (Luninance) --
			if device.deviceTypeId == "hueMotionLightSensor":
				## self.debugLog("parseOneHueSensorDataV1: Parsing Hue sensor ID %s (\"%s\")." % (device.pluginProps.get('sensorId', ""), sensor.get('name', "no name")))

				# Separate out the specific Hue sensor data.
				# Get the name of the sensor as it appears on the Hue bridge.
				luminanceRaw = sensor['state'].get('lightlevel', 0)
				dark = sensor['state'].get('dark', True)
				# If a sensor is disabled on the bridge, the value will be None so we have to account for this.
				if dark is None:
					dark = True
				daylight = sensor['state'].get('daylight', False)
				# If a sensor is disabled on the bridge, the value will be None so we have to account for this.
				if daylight is None:
					daylight = False
				darkThreshold = sensor['config'].get('tholddark', 0)
				thresholdOffset = sensor['config'].get('tholdoffset', 0)


				# Only convert raw luminance values to lux if the sensor is enabled on the bridge.
				if enabledOnHub:
					# Convert raw luminance reading to lux.
					try:
						luminance = round(pow(10.0, (luminanceRaw - 1.0) / 10000.0),1)
						darkThreshold = pow(10.0, (darkThreshold - 1.0) / 10000.0)
						thresholdOffset = pow(10.0, (thresholdOffset - 1.0) / 10000.0)
					except TypeError:
						# In rare circumstances, the value returned from the Hue bridge for
						# luminanceRaw might not be a number.  Rather than throw a Python
						# error in the Indigo log, let's just ignore the error and set
						# the lux value and the thresholds to 0 for now.
						luminance = 0.0
						darkThreshold = 0.0
						thresholdOffset = 0.0

					# If the luminanceRaw value is 0, that means the light level is blow
					# detectable levels, which should be reported as a light level of 0 lux.
					if luminanceRaw == 0:
						luminance = 0.0

					# Determine to how many decimal places the sensor value should be
					# rounded based on how much luminance there is.
					if 0 < luminance < 10:
						sensorPrecision = 2
					elif 10 <= luminance < 100:
						sensorPrecision = 1
					else:
						sensorPrecision = 0
					# Now round and set the sensorValue.
					if sensorPrecision > 0:
						sensorValue = round(luminance, sensorPrecision)
					else:
						sensorValue = int(round(luminance, 0))
					sensorUiValue = "{} lux".format(sensorValue)

				# Now do the same for the darkThreshold and thresholdOffset values.
				if 0 < darkThreshold < 10:
					thresholdPrecision = 2
				elif 10 <= darkThreshold < 100:
					thresholdPrecision = 1
				else:
					thresholdPrecision = 0
				if thresholdPrecision > 0:
					darkThreshold = round(darkThreshold, thresholdPrecision)
				else:
					darkThreshold = int(round(darkThreshold, 0))

				if 0 < thresholdOffset < 10:
					offsetPrecision = 2
				elif 10 <= thresholdOffset < 100:
					offsetPrecision = 1
				else:
					offsetPrecision = 0
				# Now round and set the sensorValue.
				if offsetPrecision > 0:
					thresholdOffset = round(thresholdOffset, offsetPrecision)
				else:
					thresholdOffset = int(round(thresholdOffset, 0))

				# Set the sensor on state based on whether it's daylight or not.
				if daylight:
					sensorIcon = indigo.kStateImageSel.LightSensorOn
				else:
					sensorIcon = indigo.kStateImageSel.LightSensor

				if True:
					stateUpdateList = self.checkIfUpdateState(device, 'dark', 			dark, 			stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device, 'darkThreshold',	darkThreshold,	stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(device, 'daylight', 		daylight, 		stateUpdateList=stateUpdateList )

				# Update the sensor value, but only if the sensor is enabled on the bridge.
				if enabledOnHub:
					# Log any change to the sensorValue.
					if sensorValue != device.sensorValue:
						if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  {}".format(device.name, sensorUiValue))
					stateUpdateList = self.checkIfUpdateState(device, 'luminance', 		luminance, decimalPlaces=sensorPrecision , 		stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, 'luminanceRaw',	luminanceRaw, decimalPlaces=sensorPrecision ,	stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(device, 'sensorValue', 	sensorValue, decimalPlaces=sensorPrecision,	uiValue=sensorUiValue, uiImage=sensorIcon,  	stateUpdateList=stateUpdateList,)

			# -- Hue Dimmer Switch --
			if device.deviceTypeId in keventButtonSettings:
				shortcut = keventButtonSettings[device.deviceTypeId]
				#deviceMode = sensor['config'].get('devicemode', "") not used

				errorFound 		= 0
				lastButtonPressed 	= 0
				onStateBool 		= False
				buttonOn			= False
				buttonHold			= False
				buttonReleaseShort	= False
				buttonReleaseLong	= False
				buttonLongPress		= False
				buttonRelease 		= False
				buttonBeingHeld 	= False
				eventType 			= -1

				buttonEventID	= sensor['state'].get('buttonevent', 0)
				if buttonEventID is None:	buttonEventID = 0
				if buttonEventID == 0: 		errorFound = 1

				if errorFound == 0:
					try:
						ii = buttonEventID//shortcut['findbuttonNumbers']['//'] # for eg evtypeID = 3002 gives 3
						if ii not in shortcut['findbuttonNumbers']['buttonNumbers']:
							errorFound = 2
						else:
							lastButtonPressed = shortcut['findbuttonNumbers']['buttonNumbers'][ii]
							if  lastButtonPressed == 0:
								errorFound = 3
							else:
								kk = buttonEventID%shortcut['findEventType']['%']  # for eg evtypeID = 3002 gives 2
								if kk not in shortcut['findEventType']['evType']:
									errorFound = 4
								else:
									eventType = shortcut['findEventType']['evType'][kk]
					except Exception:
						errorFound = 5
						self.indiLOG.log(self.sendDeviceUpdatesTo, "{:42s} dType:{}, buttonEID: {},  eventType:{}, lastButtonPressed:{}, errorFound:{}".format(device.name, device.deviceTypeId, buttonEventID, eventType, lastButtonPressed, errorFound))


				if errorFound == 0:
					if eventType == 0 and shortcut['eventTypesEnabled'][eventType]:
						# Update the last button pressed state variable.
						# Sometimes the Hue bridge doesn't detect button releases from the Dimmer Switch and
						#   will continue to show the most recent button event as the initial press event.
						#   If the lastUpdated value from the Hue bridge hasn't changed, then allow the button
						#   on state to revert back to OFF (False) as set above. But if the lastUpdated value
						#   from the Hue bridge is different, then this must be a new initial button press,
						#   so set the button on state to True.
						if changedTimeStamp:
							buttonOn = True
							# Log any change to the onState.
							if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  {}  {}".format(device.name, shortcut['buttontexts'][lastButtonPressed], shortcut['textSuffix'][eventType]))

					elif eventType == 1 and shortcut['eventTypesEnabled'][eventType]:
						buttonOn = True
						buttonHold = True
						# Don't write to the Indigo log unless this is the first time this status has been seen.
						if buttonHold != device.states[shortcut['stateNames'][lastButtonPressed]+shortcut['stateSuffix'][1]]:
							if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  {}  {}".format(device.name, shortcut['buttontexts'][lastButtonPressed],  shortcut['textSuffix'][eventType]))

					elif eventType == 2 and shortcut['eventTypesEnabled'][eventType]:
						buttonReleaseShort = True
						# We're checking to see if a button press event was missed since we can only check the
						#   Hue bridge every 2 seconds or so.  If the last button event was a button release
						#   but the current device state for the button shows it was never on, and the lastUpdated
						#   time on the Hue bridge is different than that in the Indigo device, then the button
						#   had to have been pressed at some point, so we'll set the button ON state to True.
						if changedTimeStamp:
							# Update the Indigo log about the received button event regardless of current on state.
							if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  {}  {}".format(device.name, shortcut['buttontexts'][lastButtonPressed],  shortcut['textSuffix'][eventType]))
							if not device.states[shortcut['stateNames'][lastButtonPressed]+shortcut['stateSuffix'][0]]:
								buttonOn = True
						# Conversely, if the Indigo device state for the button is currently set to True, but
						#   the lastUpdated time on the bridge is the same as on the Indigo device, that means
						#   we set it to True the last time around and now we need to set it back to False.
						#   so we'll just leave the button1On variable set to the initial False assignment above.

					elif eventType == 3 and shortcut['eventTypesEnabled'][eventType]:
						buttonReleaseLong = True
						if changedTimeStamp:
							# Update the Indigo log regardless of current button on state.
							if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  {}  {}".format(device.name, shortcut['buttontexts'][lastButtonPressed],  shortcut['textSuffix'][eventType]))
							if not device.states[shortcut['stateNames'][lastButtonPressed]+shortcut['stateSuffix'][0]]:
								buttonOn = True

					elif eventType == 4 and shortcut['eventTypesEnabled'][eventType]:
						buttonLongPress = True
						if changedTimeStamp:
							# Update the Indigo log regardless of current button on state.
							if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  {}  {}".format(device.name, shortcut['buttontexts'][lastButtonPressed],  shortcut['textSuffix'][eventType]))
							if not device.states[shortcut['stateNames'][lastButtonPressed]+shortcut['stateSuffix'][0]]:
								buttonOn = True


					elif eventType == 5 and shortcut['eventTypesEnabled'][eventType]:
						buttonOn = True
						# If the lastUpdated value is different, this is a new button press. Log it.
						if changedTimeStamp:
							if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  {} {}".format(device.name, shortcut['buttontexts'][lastButtonPressed],  shortcut['textSuffix'][eventType]))
						else:
							# Looks like the button is being held down.
							buttonHold = True
							buttonBeingHeld = True
							# If the Indigo device doesn't show that a button is already being held, report a button hold in the log.
							if buttonBeingHeld != device.states['buttonBeingHeld']:
								if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  {} {}".format(device.name, shortcut['buttontexts'][lastButtonPressed],  shortcut['textSuffix'][eventType]))

					elif eventType == 6 and shortcut['eventTypesEnabled'][eventType]:
						buttonRelease = True
						if changedTimeStamp:
							# Update the Indigo log about the received button event regardless of current on state.
							if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  {}  {}".format(device.name, shortcut['buttontexts'][lastButtonPressed],  shortcut['textSuffix'][eventType]))
							if not device.states[shortcut['stateNames'][lastButtonPressed]+shortcut['stateSuffix'][0]]: buttonOn = True
						else:
							buttonRelease = False# reset at next cycle

					# Update the states on the device.
					if shortcut['eventTypesEnabled'][0]:	stateUpdateList = self.checkIfUpdateState(device, shortcut['stateNames'][lastButtonPressed]+shortcut['stateSuffix'][0], buttonOn, 				stateUpdateList=stateUpdateList)
					if shortcut['eventTypesEnabled'][1]:	stateUpdateList = self.checkIfUpdateState(device, shortcut['stateNames'][lastButtonPressed]+shortcut['stateSuffix'][1], buttonHold, 			stateUpdateList=stateUpdateList)
					if shortcut['eventTypesEnabled'][2]:	stateUpdateList = self.checkIfUpdateState(device, shortcut['stateNames'][lastButtonPressed]+shortcut['stateSuffix'][2], buttonReleaseShort, 	stateUpdateList=stateUpdateList)
					if shortcut['eventTypesEnabled'][3]:	stateUpdateList = self.checkIfUpdateState(device, shortcut['stateNames'][lastButtonPressed]+shortcut['stateSuffix'][3], buttonReleaseLong, 		stateUpdateList=stateUpdateList)
					if shortcut['eventTypesEnabled'][4]:	stateUpdateList = self.checkIfUpdateState(device, shortcut['stateNames'][lastButtonPressed]+shortcut['stateSuffix'][4], buttonLongPress, 		stateUpdateList=stateUpdateList)
					if shortcut['eventTypesEnabled'][6]:	stateUpdateList = self.checkIfUpdateState(device, shortcut['stateNames'][lastButtonPressed]+shortcut['stateSuffix'][6], buttonRelease, 			stateUpdateList=stateUpdateList)

					if shortcut['eventTypesEnabled'][5]:	stateUpdateList = self.checkIfUpdateState(device, 											shortcut['stateSuffix'][5], buttonBeingHeld, 		stateUpdateList=stateUpdateList)
					if True:
															stateUpdateList = self.checkIfUpdateState(device, 'lastButtonPressed', 													lastButtonPressed, 		stateUpdateList=stateUpdateList)
															stateUpdateList = self.checkIfUpdateState(device, 'buttonEventID', 														buttonEventID,			stateUpdateList=stateUpdateList)
					if buttonOn:							stateUpdateList = self.checkIfUpdateState(device, 'onOffState', 														True,   uiImage=indigo.kStateImageSel.PowerOn ,					stateUpdateList=stateUpdateList)
					else:									stateUpdateList = self.checkIfUpdateState(device, 'onOffState', 														False,   uiImage=indigo.kStateImageSel.PowerOff ,  					stateUpdateList=stateUpdateList)

				# End if this is a Switch sensor.



			# -- Hue Smart Button --
			if device.deviceTypeId == "hueRotaryWallRing":
				## self.debugLog("parseOneHueSensorDataV1: Parsing Hue sensor ID %s (\"%s\")." % (device.pluginProps.get('sensorId', ""), sensor.get('name', "no name")))

				rotaryEventID = "1"
				expectedEventDuration = 0
				expectedRotation = 0
				
				# Separate out the specific Hue sensor data.
				try: rotaryEventID = str((sensor['state'].get('rotaryevent', 1)))
				except: pass

				try: expectedEventDuration = int(sensor['state'].get('expectedeventduration', 0))
				except: pass

				try: expectedRotation = int(sensor['state'].get('expectedrotation', 0))
				except: pass


				if changedTimeStamp:
					# Update the Indigo log regardless of current button on state.
					if logChanges: self.indiLOG.log(sendLog, "Received: {:42s}  rotationID:{}, duration:{}, rotation:{} ".format(device.name, rotaryEventID, expectedEventDuration, expectedRotation))
					onStateBool = True
				else:
					onStateBool = False

				# Update the states on the device.
				if True:
												stateUpdateList = self.checkIfUpdateState(device, 'rotaryEventID', 								rotaryEventID, 			stateUpdateList=stateUpdateList)
												stateUpdateList = self.checkIfUpdateState(device, 'expectedEventDuration', 						expectedEventDuration,	stateUpdateList=stateUpdateList)
												stateUpdateList = self.checkIfUpdateState(device, 'expectedRotation', 							expectedRotation, 		stateUpdateList=stateUpdateList)
				if onStateBool:					stateUpdateList = self.checkIfUpdateState(device, 'onOffState', 								True, uiImage=indigo.kStateImageSel.PowerOn , 					stateUpdateList=stateUpdateList)
				else:							stateUpdateList = self.checkIfUpdateState(device, 'onOffState', 								False, uiImage=indigo.kStateImageSel.PowerOff , 					stateUpdateList=stateUpdateList)
				if False:
					if onStateBool:					stateUpdateList = self.checkIfUpdateState(device, 'onOffState', 								True, uiValue="on", uiImage=indigo.kStateImageSel.PowerOn , 					stateUpdateList=stateUpdateList)
					else:							stateUpdateList = self.checkIfUpdateState(device, 'onOffState', 								False, uiValue="off", uiImage=indigo.kStateImageSel.PowerOff , 					stateUpdateList=stateUpdateList)


			# End if this is a Hue Smart Button sensor.

			if stateUpdateList != list() or changedTimeStamp:
				stateUpdateList.append( {"key":"lastUpdated", "value":lastUpdated} )
				self.updateDeviceState(device, stateUpdateList, calledFrom="parseOneHueSensorDataV1")

			self.updateDeviceProps(device, tempProps)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return


	# Resolve the ON-command brightness for a light/group
	########################################
	def getOnBrightnessPercent(self, device):
		"""
		Resolve the brightness (%) to apply when a light/group is turned ON, per its onBrightnessMode
		device prop: 'standard' -> plugin-wide self.onBrightnessMode, 'default' -> the device's Default
		Brightness, 'last' -> keep the last brightness.

		Args:
		    device (indigo.device): the light or group being turned on

		Returns:
		    int 1-100 to force that brightness, or None to keep/restore the last brightness
		"""
		if device.deviceTypeId == "hueOnOffDevice":		# on/off plug has no brightness
			return None
		mode = device.pluginProps.get('onBrightnessMode', 'default')
		if mode == 'standard':
			mode = getattr(self, 'onBrightnessMode', 'default')
		if mode != 'default':							# 'last' (or anything unexpected) -> keep last brightness
			return None
		# Default Brightness value source: 'plugin' = plugin-wide config value, 'manual' = this light's own value
		source = device.pluginProps.get('defaultBrightnessSource', 'plugin')
		if source == 'manual':
			try:	pct = int(device.pluginProps.get('defaultBrightness', 0))
			except Exception:	pct = 0
		else:
			pct = getattr(self, 'defaultBrightnessGlobal', 80)
		if pct <= 0:									# nothing usable -> keep last brightness
			return None
		return min(100, max(1, pct))

	# Turn Device On or Off
	########################################
	def doOnOff(self, device, onState, rampRate=-1, showLog=True):
		"""
		Send an on/off command to the Hue bridge for a light or group device via V1 or V2 API.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    onState (bool): True to turn the device on, False to turn it off
		    rampRate (int, default -1): transition time in seconds (-1 uses the device default)
		    showLog (bool, default True): if True, log the command to the Indigo log

		Returns:
		    None
		"""
		if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,"Starting doOnOff. onState: {}, rampRate: {}. Device: {}".format(onState, rampRate, device))
		# onState:		Boolean on state.  True = on. False = off.
		# rampRate:		Optional float from 0 to 540.0 (higher values will probably work too).
		try:
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return

			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:	sendLog = 20
			else: 										sendLog = self.sendDeviceUpdatesTo


			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  
			
			rampRate = self.getRampRate(device, rampRate)

	
			if self.apiVersion[hubNumber] == "1":
				# Skip ramp rate and brightness stuff for on/off only devices.
				if theType != "hueOnOffDevice":
	
					# Get the current brightness. Range is 0-100.
					currentBrightness = int(device.states['brightnessLevel'])
					savedBrightness = int(device.states['brightness_on'])
					# Resolve the ON brightness per the device's onBrightnessMode (default / last / standard).
					onPct = self.getOnBrightnessPercent(device)
					if onPct is not None:
						# 'default' mode: force the configured Default Brightness (convert % -> 1-255).
						savedBrightness = int(round(onPct * 255.0 / 100.0))
					else:
						# 'last' mode: keep last brightness; if already at it and <100%, go to 100% (toggle-to-full)
						if currentBrightness < 100 and currentBrightness == int(round(savedBrightness * 100.0 / 255.0)):
							savedBrightness = 255
	
				# Sanity check for an IP address
				if ipAddress is None:
					self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com")
					return
	
				# If the requested onState is True (on), then use the
				#   saved brightness level (which was determined above).
				if onState:
					# Skip ramp rate and brightness stuff for on/off devices.
					if theType == "hueOnOffDevice":
						# Create the JSON object, ignoring brightness level and ramp rate for on/off devices,
						# and send the command to the bridge.
						requestData = json.dumps({"on": onState})
					else:
						# If the bulb's saved brightness is zero or less (for some reason), use a default value of 100% on (255).
						if savedBrightness <= 0:
							savedBrightness = 255
						# Create the JSON object for other types of devices based on whether they allow ON transition times.
						if device.pluginProps.get('noOnRampRate', False):
							requestData = json.dumps({"bri": savedBrightness, "on": onState})
						else:
							requestData = json.dumps({"bri": savedBrightness, "on": onState, "transitiontime": rampRate})
					# Create the command based on whether this is a group or light device.
					#baseHttp = self.baseHTTPAddress(hubNumber)
					if theType == "hueGroup":
						command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], theId)
					else:
						command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/lights/{}/state".format(ipAddress, self.hostIds[hubNumber], theId)
					if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Sending URL request: {}".format(command))
	
					try:
						self.setBridgeBusy(hubNumber, command,calledFrom="doOnOff")
						r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
						self.resetBridgeBusy(hubNumber, command, len(r.content))
					except requests.exceptions.Timeout:
						self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(9)".format(ipAddress, kTimeout))
						self.resetBridgeBusy(hubNumber, "", 0)
						return
					except requests.exceptions.ConnectionError:
						self._createBridgeSession(hubNumber, force=True)   # drop stale connection
						self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
						self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(10)".format(ipAddress))
						self.resetBridgeBusy(hubNumber, "", 0)
						return
					if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,"Got response - {}".format(r.content) )
					# Customize the log and device update based on whether this is an on/off device or not.
					if theType  == "hueOnOffDevice":
						# Send the log to the console if showing the log is enabled.
						if showLog:
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" on".format(device.name))
						# Update the Indigo device.
						if self.decideMyLog("UpdateIndigoDevices"): self.indiLOG.log(10,">>onOffState onoff {:35} v:True".format(device.name[:35]))
						self.updateDeviceState(device, 'onOffState', True)
					else:
						tempBrightness = int(round(savedBrightness * 100.0 / 255.0))
						# Compensate for rounding to zero.
						if tempBrightness == 0:
							tempBrightness = 1
						# Log the change (if enabled).
						if showLog:
							# Customize the log based on whether the device supports ON transition time or not.
							if device.pluginProps.get('noOnRampRate', False):
								if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {}.".format(device.name,tempBrightness ))
							else:
								if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {}, at ramp rate:{} sec".format( device.name, tempBrightness, rampRate / 10.0 ))
						# Update the Indigo device.
						self.updateDeviceState(device, [
							{'key': 'brightness_on', 'value': tempBrightness},
							{'key': 'brightnessLevel', 'value': tempBrightness},
							{'key': 'onOffState', 'value': True},
						])
				else:
					# Bulb is being turned off.
					# Create the JSON object based on what device type we're working with.
					if device.deviceTypeId  == "hueOnOffDevice":
						requestData = json.dumps({"on": onState})
					else:
						# If the current brightness is lower than 6%, use a ramp rate of 0
						#   because dimming from that low of a brightness level to 0 isn't noticeable.
						if currentBrightness < 6:
							rampRate = 0
						# Create the JSON object for other types of devices based on whether they allow OFF transition times.
						if device.pluginProps.get('noOffRampRate', False):
							requestData = json.dumps({"on": onState})
						else:
							requestData = json.dumps({"on": onState, "transitiontime": rampRate})
					# Create the command based on whether this is a light or group device.
					if theType== "hueGroup":
						command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], theId)
					else:
						command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/lights/{}/state".format(ipAddress, self.hostIds[hubNumber], theId)
					if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Sending URL request: {} with data: {}".format(command, requestData))
					try:
						self.setBridgeBusy(hubNumber, command,calledFrom="doOnOff-2")
						r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
						self.resetBridgeBusy(hubNumber, command, len(r.content))
					except requests.exceptions.Timeout:
						self.resetBridgeBusy(hubNumber, "", 0)
						self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(11)".format(ipAddress, kTimeout))
						return
					except requests.exceptions.ConnectionError:
						self._createBridgeSession(hubNumber, force=True)   # drop stale connection
						self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
						self.resetBridgeBusy(hubNumber, "", 0)
						self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(12)".format(ipAddress))
						return
					if logChanges or self.decideMyLog("ReadFromBridge"): self.indiLOG.log(sendLog,"Got response - {}".format(r.content) )
					# Customize the log and device update based on whether this is an on/off device or other device.
					if theType == "hueOnOffDevice":
						# Log the change.
						if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off".format(device.name))
						# Update the Indigo device.
						self.updateDeviceState(device, 'onOffState', False)
					else:
						# Log the change (if showing the log is enabled).
						#   Some devices may not support transition times when turning off. Check for that.
						if showLog:
							if device.pluginProps.get('noOffRampRate', False):
								if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off.".format( device.name))
							else:
								if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off. At ramp rate {} sec.".format( device.name, rampRate / 10.0))
						# Update the Indigo device.
						self.updateDeviceState(device, [
							{'key': 'brightnessLevel', 'value': 0},
							{'key': 'onOffState', 'value': False},
						])
					
					
			else:  # apiupdateAllHueListsV2()
				if theType == "hueOnOffDevice":						rampRate = 0
				if onState:
					if device.pluginProps.get('noOnRampRate', False): rampRate = 0
					if rampRate > 0:
						requestData = {  'on': {'on':True}, "dynamics": { "duration": rampRate*100} }
					else:
						requestData = {  'on': {'on':True} }
					# 'default' mode: force the configured Default Brightness on turn-on ('last' -> let the bridge restore)
					onPct = self.getOnBrightnessPercent(device)
					if onPct is not None:
						requestData['dimming'] = {'brightness': onPct}
				else:
					if int(device.states.get('brightnessLevel',0)) < 6:rampRate = 0
					if device.pluginProps.get('noOffRampRate', False): 	rampRate = 0
					if rampRate > 0:
						requestData = {   'on':{'on':False},  "dynamics": { "duration": rampRate*100} }
					else:
						requestData = {   'on':{'on':False}}
					
				self.prepHpptCallV2(hubNumber, device, requestData)
				return 

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

		return




	# Set Brightness
	########################################
	def doBrightness(self, device, brightness, rampRate=-1., showLog=True):
		"""
		Send a brightness level command to the Hue bridge for a light or group via V1 or V2 API.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    brightness (int): brightness level (0–255 for API calls, or 0–100 percent)
		    rampRate (float, default -1.): transition time in seconds (-1 uses the device default)
		    showLog (bool, default True): if True, log the command to the Indigo log

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting doBrightness. brightness: {}, rampRate: {}, showLogs: {}. Device: {}".format(brightness, rampRate, showLog, device.name))
		# brightness:	Integer from 0 to 255.
		# rampRate:		Optional float from 0 to 540.0 (higher values will probably work too).
		# showLog:		Optional boolean. False = hide change from Indigo log.
		try:
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:	sendLog = 20
			else: 										sendLog = self.sendDeviceUpdatesTo

			# Sanity check for an IP address
			if ipAddress is None:
				self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com")
				return
			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  

			rampRate = self.getRampRate(device, rampRate)

			currentBrightness = 0
			if theType != "hueOnOffDevice":
				# Get the current brightness level.
				#currentBrightness = int(device.states.get('brightnessLevel', 100))
				currentBrightness = int(device.states.get('brightness_on', 100))

			if self.apiVersion[hubNumber] == "1":
				# If requested brightness is greater than 0, proceed. Otherwise, turn off the bulb.
				if brightness > 0:
					# Skip ramp rate and brightness stuff for on/off only devices.
					if theType == "hueOnOffDevice":
						requestData = json.dumps({"on": True})
					else:
						# Create the JSON based on if a ramp rate should be used or not and if the device is already on or not.
						if device.pluginProps.get('noOnRampRate', False) and currentBrightness == 0:
							requestData = json.dumps({"bri": int(brightness), "on": True})
						else:
							requestData = json.dumps({"bri": int(brightness), "on": True, "transitiontime": rampRate})
					# Create the command based on whether this is a light or group device.
					if theType == "hueGroup":
						command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], theId)
					else:
						command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/lights/{}/state".format(ipAddress, self.hostIds[hubNumber], theId)
					if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Sending URL request: {}, data:{}".format(command, requestData))
					try:
						self.setBridgeBusy(hubNumber, command,calledFrom="doBrightness")
						r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
						self.resetBridgeBusy(hubNumber, command, len(r.content))
					except requests.exceptions.Timeout:
						self.resetBridgeBusy(hubNumber, "", 0)
						self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(13)".format(ipAddress, kTimeout))
						# Don't display the error if it's been displayed already.
						return
					except requests.exceptions.ConnectionError:
						self._createBridgeSession(hubNumber, force=True)   # drop stale connection
						self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
						self.resetBridgeBusy(hubNumber, "", 0)
						self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(14)".format(ipAddress))
						# Don't display the error if it's been displayed already.
						return
					if logChanges or self.decideMyLog("ReadFromBridge"): self.indiLOG.log(sendLog,"Got response - {}".format(r.content))
					# Log the change.
					tempBrightness = int(round(brightness * 100.0 / 255.0))
					# Compensate for rounding to zero.
					if tempBrightness == 0:
						tempBrightness = 1
					# Only log changes if we're supposed to.
					if showLog:
						if device.pluginProps.get('noOnRampRate', False) and currentBrightness == 0:
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {}.".format( device.name, tempBrightness))
						else:
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {}, at ramp rate:{} sec".format( device.name, tempBrightness, rampRate / 10.0 ))
	
					# Update the device brightness (which automatically changes on state).
					self.updateDeviceState(device, [
						{'key': 'brightnessLevel', 'value': int(tempBrightness)},
						{'key': 'brightness_on', 'value': int(tempBrightness)},
					])
				else:
					# Skip ramp rate and brightness stuff for on/off only devices.
					if theType == "hueOnOffDevice":
						# Create the JSON request.
						requestData = json.dumps({"on": False})
					else:
						# Requested brightness is 0 (off).
						# If the current brightness is lower than 6%, use a ramp rate of 0
						#   because dimming from that low of a brightness level to 0 isn't noticeable.
						if currentBrightness < 6:
							rampRate = 0
						# Create the JSON request.
						if device.pluginProps.get('noOffRampRate', False):
							requestData = json.dumps({"on": False})
						else:
							requestData = json.dumps({"transitiontime": rampRate, "on": False})
					# Create the command based on whether this is a light or group device.
					if theType== "hueGroup":
						command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], theId)
					else:
						command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/lights/{}/state".format(ipAddress, self.hostIds[hubNumber], theId)
					if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Sending URL request: {}, data:{}".format(command, requestData))
					try:
						self.setBridgeBusy(hubNumber, command,calledFrom="doBrightness-2")
						r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
						self.resetBridgeBusy(hubNumber, command, len(r.content))
					except requests.exceptions.Timeout:
						self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(15)".format(ipAddress, kTimeout))
						self.resetBridgeBusy(hubNumber, "", 0)
						return
					except requests.exceptions.ConnectionError:
						self._createBridgeSession(hubNumber, force=True)   # drop stale connection
						self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
						self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(16)".format(ipAddress))
						self.resetBridgeBusy(hubNumber, "", 0)
						return
					if logChanges or self.decideMyLog("ReadFromBridge"): self.indiLOG.log(sendLog,"Got response - {}".format(r.content))
					# Log the change.
					if showLog:
						if device.pluginProps.get('noOffRampRate', False):
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off".format( device.name ))
						else:
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off, at ramp rate:{} sec".format( device.name, rampRate / 10.0 ))
					# Update the device brightness (which automatically changes on state).
					self.updateDeviceState(device, 'brightnessLevel', 0)

			else:  # apiv2 
				if theType == "hueOnOffDevice":							rampRate = 0
				if brightness > 0:
					if device.pluginProps.get('noOnRampRate', False): 	rampRate = 0
					if rampRate > 0:
						requestData = { 'dimming':{'brightness': round(float(brightness/self.rgbmaxAPi1*self.rgbmaxAPi2 ),2)},   "dynamics": { "duration": rampRate*100}, 'on': {'on':True}}
					else:
						requestData = { 'dimming':{'brightness': round(float(brightness/self.rgbmaxAPi1*self.rgbmaxAPi2 ),2)},'on': {'on':True}}
				else:
					if currentBrightness < 6:							rampRate = 0
					if device.pluginProps.get('noOffRampRate', False): 	rampRate = 0
					if rampRate > 0:
						requestData = {  'on':{'on':False}, "dynamics": { "duration": rampRate*100}}
					else:
						requestData = {  'on':{'on':False}}
					
				self.prepHpptCallV2(hubNumber, device, requestData )
				return 

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Set RGB Levels
	########################################
	def doRGB(self, device, red, green, blue, rampRate=-1., showLog=True):
		"""
		Send an RGB color command to the Hue bridge, converting to HSB for V1 or xy for V2 API.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    red (float): red channel value (0–100 or 0–255 depending on context)
		    green (float): green channel value (0–100 or 0–255 depending on context)
		    blue (float): blue channel value (0–100 or 0–255 depending on context)
		    rampRate (float, default -1.): transition time in seconds (-1 uses the device default)
		    showLog (bool, default True): if True, log the command to the Indigo log

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting doRGB. RGB: {}, {}, {},".format(red, green, blue))
		# red:			Integer from 0 to 255.
		# green:		Integer from 0 to 255.
		# blue:			Integer from 0 to 255.
		# rampRate:		Optional float from 0 to 540.0 (higher values will probably work too).
		try:
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:	sendLog = 20
			else: 										sendLog = self.sendDeviceUpdatesTo

			sendLog = 20

			# Make sure the device is capable of rendering color.
			if not device.pluginProps.get('SupportsRGB', False):
				self.doErrorLog("Cannot set RGB values. The \"{}\" device does not support color.".format(device.name))
				return

			if ipAddress is None:
				self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com")
				return

			# Get the model ID of the device.
			modelId = device.states.get('modelId', "")
			
			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  

			# If a rampRate wasn't specified (default of -1 assigned), use the default.
			#   (rampRate should be a float expressing transition time in seconds. Precission
			#   is limited to one-tenth seconds.
			rampRate = self.getRampRate(device, rampRate)

			currentBrightness = 0
			if theType != "hueOnOffDevice":
				# Get the current brightness level.
				currentBrightness = int(device.states.get('brightnessLevel', 100))

			if self.apiVersion[hubNumber] == "1":
				# Convert RGB to HSL (same as HSB)
				rgb = RGBColor(red, green, blue, rgb_type='wide_gamut_rgb')
				hsb = rgb.convert_to('hsv')
				# Convert hue, saturation, and brightness to Hue system compatible ranges
				hue = int(round(hsb.hsv_h * 182.0))
				saturation = int(round(hsb.hsv_s * 255.0))
				brightness = int(round(hsb.hsv_v * 255.0))
				# Send to Hue (Create JSON request based on whether brightness is zero or not).
				if brightness > 0:
					# Determine if a transition time should be used at all.
					if device.pluginProps.get('noOnRampRate', False) and currentBrightness == 0:
						if theType == "hueGroup":
							# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
							requestData = json.dumps({"bri": brightness, "hue": hue, "sat": saturation, "on": True})
						else:
							requestData = json.dumps({"bri": brightness,  "hue": hue, "sat": saturation, "on": True})
					else:
						if theType == "hueGroup":
							# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
							requestData = json.dumps({"bri": brightness, "hue": hue, "sat": saturation, "transitiontime": int(rampRate), "on": True})
						else:
							requestData = json.dumps({"bri": brightness,  "hue": hue, "sat": saturation, "transitiontime": int(rampRate), "on": True})
				else:
					# If the current brightness is below 6%, set the ramp rate to 0.
					if currentBrightness < 6:
						rampRate = 0
					# Determine if a transition time should be used at all.
					if device.pluginProps.get('noOnRampRate', False):
						# We create a separate command for when brightness is 0 (or below) because if
						#   the "on" state in the request was True, the Hue light wouldn't turn off.
						#   We also explicitly state the X and Y values (equivalent to RGB of 1, 1, 1)
						#   because the xyy object contains invalid "NaN" values when all RGB values are 0.
						if theType == "hueGroup":
							# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
							requestData = json.dumps({"bri": 0, "hue": 0, "sat": 0, "on": False})
						else:
							requestData = json.dumps({"bri": 0,  "hue": 0, "sat": 0, "on": False})
					else:
						if theType== "hueGroup":
							# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
							requestData = json.dumps({"bri": 0, "hue": 0, "sat": 0, "transitiontime": int(rampRate), "on": False})
						else:
							requestData = json.dumps({"bri": 0,  "hue": 0, "sat": 0, "transitiontime": int(rampRate), "on": False})

				# Create the HTTP command and send it to the bridge.
				# Create the command based on whether this is a light or group device.
				if theType == "hueGroup":
					command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], theId)
				else:
					command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/lights/{}/state".format(ipAddress, self.hostIds[hubNumber], theId)
				if logChanges or self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(sendLog,"Data: {}, URL: {}".format(requestData, command))
				try:
					self.setBridgeBusy(hubNumber, command,calledFrom="doRGB")
					r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
					self.resetBridgeBusy(hubNumber, command, len(r.content))
				except requests.exceptions.Timeout:
					self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(17)".format(ipAddress, kTimeout))
					self.resetBridgeBusy(hubNumber, "", 0)
					return
				except requests.exceptions.ConnectionError:
					self._createBridgeSession(hubNumber, force=True)   # drop stale connection
					self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
					self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(18)".format(ipAddress))
					self.resetBridgeBusy(hubNumber, "", 0)
					return
				if logChanges or self.decideMyLog("ReadFromBridge"): self.indiLOG.log(sendLog,"Got response - {}".format(r.content))
				# Update on Indigo
				if brightness > 0:
					# Convert brightness to a percentage.
					brightness = int(round(brightness / self.rgbmaxAPi1*100 ))
					# Log the change (if enabled).
					if showLog:
						# Exclude mention of ramp rate if none was used.
						if device.pluginProps.get('noOnRampRate', False) and currentBrightness == 0:
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {}  with RGB values {},{},{}.".format( device.name, brightness, red , green, blue) )
						else:
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {}  with RGB values {},{},{}.  at ramp rate  {} sec.".format( device.name, brightness, red , green, blue, rampRate / 10.0 ))
					# Update the device state.
					self.updateDeviceState(device, [
						{'key': 'brightness_on', 'value': brightness},
						{'key': 'brightnessLevel', 'value': brightness},
					])
				else:
					# Log the change.
					if showLog:
						# Exclude mention of ramp rate if none was used.
						if device.pluginProps.get('noOnRampRate', False):
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off".format( device.name ))
						else:
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off, at ramp rate:{} sec".format( device.name, rampRate / 10.0 ))
					# Update the device state.
					self.updateDeviceState(device, 'brightnessLevel', 0)
				# Update the other device states.
				self.updateDeviceState(device, [
					{'key': 'colorMode', 'value': "xy"},
					{'key': 'hue', 'value': self.normalizeHue(hue, device)},
					{'key': 'saturation', 'value': saturation},
				])
				# We don't set the colorRed, colorGreen, and colorBlue states
				#   because Hue devices are not capable of the full RGB color
				#   gamut and when the Hue bridge updates the HSB values to reflect
				#   actual displayed light, the interpreted RGB values will not
				#   match the values entered by the user in the Action dialog.

	
			else:  # api v2  ONLY accepts  xy not hue etc . rgb must be 0-255 

				if device.pluginProps.get('noOnRampRate', False):	rampRate = 0
				if currentBrightness < 6:							rampRate = 0
				if theType == "hueOnOffDevice":					  	rampRate = 0

				if red > 0 or  green > 0 or blue > 0:
					if device.pluginProps.get('noOnRampRate', False): rampRate = 0

					gamut = device.pluginProps.get('gamut', 'C').upper()
					if   gamut == 'B':	xxxxx = Converter(GamutB)
					elif gamut == 'A':	xxxxx = Converter(GamutA)
					else:				xxxxx = Converter(GamutC)
					x,y, brightness = xxxxx.rgb_to_xyY(red, green, blue)
					#self.indiLOG.log(sendLog,"Data rgb from xy  x:{}, y:{},  bri:{} ".format( x,y, brightness))
					requestData = {'color': {'xy':{'x':round(x,4), 'y':round(y,4)} },  'dimming':{'brightness': round(float(brightness),2)},   "dynamics": { "duration": rampRate*100}, 'on': {'on':True}}
				else:
					if device.pluginProps.get('noOffRampRate', False): 	rampRate = 0
					requestData = {  'on':{'on':False}, "dynamics": { "duration": rampRate*100}}
				
				self.prepHpptCallV2(hubNumber, device, requestData )

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return

	# getOwnerIdforServiceInDevice
	########################################
	def getOwnerIdforServiceInDevice(self, hubNumber, device, service,doPrint=False):
		"""
		Return the resource ID for a given service type within a device's V2 data entry.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    device (indigo.device): the Indigo device object being acted upon
		    service (str): the Hue service type string (e.g. 'light', 'motion')
		    doPrint (bool, default False): if True, log the HTTP request/response details

		Returns:
		    str: the Hue V2 service UUID for the given service type, or None
		"""
		try:
			shortc = self.allV2Data[hubNumber]['devices']
			devOD = str(device.states.get('ownerId','None'))
			if 	devOD == "None": return None
			if 	devOD not in shortc: return None
			if 	service not in shortc[devOD]['services']: return None
			return shortc[devOD]['services'][service][0]
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return None
		
	# Set Hue, Saturation and Brightness
	########################################
	def doHSB(self, device, hue, saturation, brightness, rampRate=-1., showLog=True):
		"""
		Send hue, saturation, and brightness values to the Hue bridge via V1 or V2 API.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    hue (float): hue value in degrees (0–360)
		    saturation (float): saturation level (0–100 percent)
		    brightness (int): brightness level (0–255 for API calls, or 0–100 percent)
		    rampRate (float, default -1.): transition time in seconds (-1 uses the device default)
		    showLog (bool, default True): if True, log the command to the Indigo log

		Returns:
		    None
		"""
		# hue:			Integer from 0 to 65535.
		# saturation:	Integer from 0 to 255.
		# brightness:	Integer from 0 to 255.
		# rampRate:		Optional float from 0 to 540.0 (higher values will probably work too).
		try:
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:	sendLog = 20
			else: 										sendLog = self.sendDeviceUpdatesTo

			if self.decideMyLog("SendCommandsToBridge") or logChanges: self.indiLOG.log(sendLog,"Starting doHSB. device:{},  HSB: {}, {}, {}." .format(device.name,  hue, saturation, brightness))

			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  

			# If a rampRate wasn't specified (default of -1 assigned), use the default.
			#   (rampRate should be a float expressing transition time in seconds. Precission
			#   is limited to one-tenth seconds.
			rampRate = self.getRampRate(device, rampRate)

			# Get the current brightness level.
			currentBrightness = int(device.states.get('brightnessLevel', 100))

			# Sanity check for an IP address
			if ipAddress is None:
				self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com")
				return

			# Make sure this device supports color.
			modelId = device.states.get('modelId', "")
			htype = device.pluginProps.get('type', "")
			if htype == kLivingWhitesDeviceIDType or htype[0:len(kOnOffOnlyDeviceIDType)] == kOnOffOnlyDeviceIDType:
				self.doErrorLog("Cannot set HSB values. The \"{}\" device does not support color.".format(device.name))
				return

			# API v2 (Pro) bridge: the V2 endpoint accepts xy chromaticity + dimming, not hue/sat.
			# Convert HSB -> RGB -> xy (same path as doRGB); xy carries only the colour (hue+saturation),
			# brightness is sent separately as dimming so it is preserved exactly. The resulting SSE event
			# updates the Indigo states (same as the doRGB / doColorTemperature v2 branches).
			if self.apiVersion[hubNumber] != "1":
				if device.pluginProps.get('noOnRampRate', False):	rampRate = 0
				if currentBrightness < 6:							rampRate = 0
				if theType == "hueOnOffDevice":						rampRate = 0
				if brightness > 0:
					hsbColor = HSVColor(hue / 182.0, saturation / 255.0, brightness / 255.0)
					rgbColor = hsbColor.convert_to('rgb')   # rgb_r/g/b come out 0-255
					gamut = device.pluginProps.get('gamut', 'C').upper()
					if   gamut == 'B':	conv = Converter(GamutB)
					elif gamut == 'A':	conv = Converter(GamutA)
					else:				conv = Converter(GamutC)
					x, y, _briFromRGB = conv.rgb_to_xyY(rgbColor.rgb_r, rgbColor.rgb_g, rgbColor.rgb_b)
					requestData = {'color': {'xy': {'x': round(x, 4), 'y': round(y, 4)}}, 'dimming': {'brightness': round(float(brightness) * 100.0 / 255.0, 2)}, "dynamics": {"duration": rampRate * 100}, 'on': {'on': True}}
				else:
					if device.pluginProps.get('noOffRampRate', False):	rampRate = 0
					requestData = {'on': {'on': False}, "dynamics": {"duration": rampRate * 100}}
				if self.decideMyLog("SendCommandsToBridge") or logChanges: self.indiLOG.log(sendLog, "doHSB v2: device:{}, requestData:{}".format(device.name, requestData))
				self.prepHpptCallV2(hubNumber, device, requestData)
				return

			# ---- API v1 bridge ----
			# If the current brightness is below 6% and the requested brightness is
			#   greater than 0, set the ramp rate to 0.
			if currentBrightness < 6 and brightness == 0:
				rampRate = 0
			brightness100 = int(round(brightness * 100.0 / 255.0))
			# Send to Hue (Create JSON request based on whether brightness is zero or not).
			if brightness > 0:
				# Exclude transition times if needed.
				if device.pluginProps.get('noOnRampRate', False) and currentBrightness == 0:
					if theType== "hueGroup":
						# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
						requestData = json.dumps({"bri":brightness, "hue":hue, "sat":saturation, "on":True})
					else:
						requestData = json.dumps({"bri":brightness,  "hue":hue, "sat":saturation, "on":True})
				else:
					if theType == "hueGroup":
						# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
						requestData = json.dumps({"bri":brightness, "hue":hue, "sat":saturation, "on":True, "transitiontime":rampRate})
					else:
						requestData = json.dumps({"bri":brightness,  "hue":hue, "sat":saturation, "on":True, "transitiontime":rampRate})
			else:
				# Exclude transition times if needed.
				if device.pluginProps.get('noOnRampRate', False):
					if theType== "hueGroup":
						# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
						requestData = json.dumps({"bri":brightness, "hue":hue, "sat":saturation, "on":False})
					else:
						requestData = json.dumps({"bri":brightness,  "hue":hue, "sat":saturation, "on":False})
				else:
					if theType== "hueGroup":
						# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
						requestData = json.dumps({"bri":brightness, "hue":hue, "sat":saturation, "on":False, "transitiontime":rampRate})
					else:
						requestData = json.dumps({"bri":brightness,  "hue":hue, "sat":saturation, "on":False, "transitiontime":rampRate})
			# Create the command based on whether this is a light or group device.
			if theType == "hueGroup":
				command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], theId)
			else:
				command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/lights/{}/state".format(ipAddress, self.hostIds[hubNumber], theId)
			if self.decideMyLog("SendCommandsToBridge") or logChanges: self.indiLOG.log(10,"SEND is {}, {}".format(command, requestData) )
			try:
				self.setBridgeBusy(hubNumber, command,calledFrom="doHSB")
				r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
				self.resetBridgeBusy(hubNumber, command, len(r.content))
			except requests.exceptions.Timeout:
				self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(19)".format(ipAddress, kTimeout))
				self.resetBridgeBusy(hubNumber, "", 0)
				return
			except requests.exceptions.ConnectionError:
				self._createBridgeSession(hubNumber, force=True)   # drop stale connection
				self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
				self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(20)".format(ipAddress))
				self.resetBridgeBusy(hubNumber, "", 0)
				return
			if self.decideMyLog("ReadFromBridge") or logChanges: self.indiLOG.log(sendLog,"Got response - {}".format(r.content))

			# Update on Indigo
			if brightness100 > 0:
				# Log the change (if enabled).
				if showLog:
					# Exclude mention of ramp rate if none was used.
					if device.pluginProps.get('noOnRampRate', False) and currentBrightness == 0:
						if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {} with hue {}, saturation {}%.".format(device.name, brightness100, int(round(hue / 182.0)), int(round(saturation * 100.0 / 255.0)) ))
					else:
						if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {} with hue {},  saturation {}%. % at ramp rate {}sec.".format(device.name, brightness100, int(round(hue / 182.0)), int(round(saturation * 100.0 / 255.0)), rampRate / 10.0 ))
				# Change the Indigo device.
				self.updateDeviceState(device, [
					{'key': 'brightnessLevel', 'value': brightness100},
					{'key': 'brightness_on', 'value': brightness100},
				])
			else:
				# Log the change.
				if showLog:
					# Exclude mention of ramp rate if none was used.
					if device.pluginProps.get('noOnRampRate', False):
						if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off.".format(device.name))
					else:
						if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off at ramp rate {} sec.".format(device.name, rampRate / 10.0))
				# Change the Indigo device.
				self.updateDeviceState(device, [
					{'key': 'brightnessLevel', 'value': 0},
					{'key': 'brightness_on', 'value': 0},
				])
			# Update the other device states.
			self.updateDeviceState(device, [
				{'key': 'colorMode', 'value': "hs"},
				{'key': 'hue', 'value': self.normalizeHue(hue, device)},
				{'key': 'saturation', 'value': int(saturation * 100.0 / 255.0)},
			])
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Set CIE 1939 xyY Values
	########################################
	def doXYY(self, device, colorX, colorY, brightness, rampRate=-1, showLog=True):
		"""
		Send CIE 1931 xyY chromaticity and brightness values to the Hue bridge via V1 API.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    colorX (float): CIE x chromaticity coordinate (0.0–1.0)
		    colorY (float): CIE y chromaticity coordinate (0.0–1.0)
		    brightness (int): brightness level (0–255 for API calls, or 0–100 percent)
		    rampRate (int, default -1): transition time in seconds (-1 uses the device default)
		    showLog (bool, default True): if True, log the command to the Indigo log

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting doXYY. xyY: {}, {}, {}. Device: {}".format(colorX, colorY, brightness, device))
		# colorX:		Integer from 0 to 1.0.
		# colorY:		Integer from 0 to 1.0.
		# brightness:	Integer from 0 to 255.
		# rampRate:		Optional float from 0 to 540.0 (higher values will probably work too).
		try:

			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:	sendLog = 20
			else: 										sendLog = self.sendDeviceUpdatesTo

			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  


			# If a rampRate wasn't specified (default of -1 assigned), use the default.
			#   (rampRate should be a float expressing transition time in seconds. Precission
			#   is limited to one-tenth seconds.
			rampRate = self.getRampRate(device, rampRate)

			# Get the current brightness level.
			currentBrightness = int(device.states.get('brightnessLevel', 100))

			# Sanity check for an IP address
			if ipAddress is None:
				self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com")
				return


			# Make sure this device supports color.
			modelId = device.pluginProps.get('modelId', "")
			htype = device.pluginProps.get('type', "")
			if htype == kLivingWhitesDeviceIDType or htype[0:len(kOnOffOnlyDeviceIDType)] == kOnOffOnlyDeviceIDType:
				self.doErrorLog("Cannot set xyY values. The \"{}\" device does not support color.".format(device.name))
				return

			# Make sure the X and Y values are sane.
			if colorX < 0.0 or colorX > 1.0:
				self.doErrorLog("The specified X chromatisety value \"{}\" for the \"{}\" device is outside the acceptable range of 0.0 to 1.0.".format(colorX, device.name))
				return
			if colorY < 0.0 or colorY > 1.0:
				self.doErrorLog("The specified Y chromatisety value \"{}\" for the \"{}\" device is outside the acceptable range of 0.0 to 1.0.".format(colorX, device.name))
				return

			# If the current brightness is below 6% and the requested brightness is
			#   greater than 0, set the ramp rate to 0.
			if currentBrightness < 6 and brightness == 0:
				rampRate = 0

			# Send to Hue (Create JSON request based on whether brightness is zero or not).
			if brightness > 0:
				# Exclude transition time if needed.
				if device.pluginProps.get('noOnRampRate', False) and currentBrightness == 0:
					if theType== "hueGroup":
						# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
						requestData = json.dumps({"bri":brightness, "xy":[colorX, colorY], "on":True})
					else:
						requestData = json.dumps({"bri":brightness,  "xy":[colorX, colorY], "on":True})
				else:
					if theType == "hueGroup":
						# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
						requestData = json.dumps({"bri":brightness, "xy":[colorX, colorY], "on":True, "transitiontime":rampRate})
					else:
						requestData = json.dumps({"bri":brightness, "xy":[colorX, colorY], "on":True, "transitiontime":rampRate})
			else:
				if theType == "hueGroup":
					# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
					requestData = json.dumps({"bri":brightness, "xy":[colorX, colorY], "on":False, "transitiontime":rampRate})
				else:
					requestData = json.dumps({"bri":brightness, "xy":[colorX, colorY], "on":False, "transitiontime":rampRate})

			# Create the command based on whether this is a light or group device.
			if theType == "hueGroup":
				command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], theId)
			else:
				command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/lights/{}/state".format(ipAddress, self.hostIds[hubNumber], theId)
			try:
				if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"SEND is {}, {}".format(command, requestData) )
				self.setBridgeBusy(hubNumber, command,calledFrom="doXYY")
				r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
				self.resetBridgeBusy(hubNumber, command, len(r.content))
			except requests.exceptions.Timeout:
				self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(21)".format(ipAddress, kTimeout))
				self.resetBridgeBusy(hubNumber, "", 0)
				return
			except requests.exceptions.ConnectionError:
				self._createBridgeSession(hubNumber, force=True)   # drop stale connection
				self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
				self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(22)".format(ipAddress))
				self.resetBridgeBusy(hubNumber, "", 0)
				return
			if logChanges or self.decideMyLog("ReadFromBridge"): self.indiLOG.log(sendLog,"Got response - {}".format(r.content) )

			# Update on Indigo
			brightness100 = int(round(brightness * 100.0 / 255.0))

			if brightness100 > 0:
				# Log the change (if enabled).
				if showLog:
					# Exclude mention of ramp rate if none was used.
					if device.pluginProps.get('noOnRampRate', False) and currentBrightness == 0:
						if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {} with x/y chromatisety values of {}/{}.".format( device.name, brightness100, round(colorX, 4), round(colorY, 4)  ))
					else:
						if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {} with x/y chromatisety values of {}/{}.  at ramp rate  {} sec.".format( device.name, brightness100, round(colorX, 4), round(colorY, 4), rampRate / 10.0 ))
				# Change the Indigo device.
				self.updateDeviceState(device, [
					{'key': 'brightnessLevel', 'value': brightness100},
					{'key': 'brightness_on', 'value': brightness100},
				])
			else:
				# Log the change.
				if showLog:
					# Exclude mention of ramp rate if none was used.
					if device.pluginProps.get('noOnRampRate', False):
						if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off,".format( device.name ))
					else:
						if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off, at ramp rate:{} sec".format( device.name, rampRate / 10.0 ))
				# Change the Indigo device.
				self.updateDeviceState(device, [
					{'key': 'brightnessLevel', 'value': 0},
					{'key': 'brightness_on', 'value': 0},
				])
			# Update the other device states.
			self.updateDeviceState(device, [
				{'key': 'colorMode', 'value': "xy"},
				{'key': 'colorX', 'value': round(colorX, 4)},
				{'key': 'colorY', 'value': round(colorY, 4)},
			])

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Set Color Temperature
	########################################
	def doColorTemperature(self, device, temperature, brightness, rampRate=-1, showLog=True):
		"""
		Send a color temperature and brightness command to the Hue bridge via V1 or V2 API.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    temperature (int): color temperature in Kelvin
		    brightness (int): brightness level (0–255 for API calls, or 0–100 percent)
		    rampRate (int, default -1): transition time in seconds (-1 uses the device default)
		    showLog (bool, default True): if True, log the command to the Indigo log

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting doColorTemperature. temperature: {}, brightness: {}. Device: {}".format(temperature, brightness, device))
		# temperature:	Integer from 2000 to 6500.
		# brightness:	Integer from 0 to 255.
		# rampRate:		Optional float from 0 to 540.0 (higher values will probably work too).
		try:
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:	sendLog = 20
			else: 										sendLog = self.sendDeviceUpdatesTo

			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  


			# If a rampRate wasn't specified (default of -1 assigned), use the default.
			#   (rampRate should be a float expressing transition time in seconds. Precission
			#   is limited to one-tenth seconds.
			rampRate = self.getRampRate(device, rampRate)

			# Make sure the color temperature value is sane.
			if temperature < 2000 or temperature > 6500:
				self.doErrorLog("Invalid color temperature value of {}. Color temperatures must be between 2000 and 6500 K.".format(temperature))
				return

			# Get the current brightness level.
			currentBrightness = int(device.states.get('brightnessLevel', 100))


			if self.apiVersion[hubNumber] == "1":
	
				# Save the submitted color temperature into another variable.
				colorTemp = temperature
	
				# Convert temperature from K to mireds.
				#   Use the ceil and add 3 to help compensate for Hue behavior that "rounds up" to
				#   the next highest compatible mired value for the device.
				temperature = int(3 + ceil(1000000.0 / temperature))
	
				# Sanity check for an IP address
				if ipAddress is None:
					self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com")
					return
				# Make sure this device supports color.
				modelId = device.states.get('modelId', "")
				htype = device.pluginProps.get('type', "")
				if htype == kLivingWhitesDeviceIDType or htype[0:len(kOnOffOnlyDeviceIDType)] == kOnOffOnlyDeviceIDType:
					self.doErrorLog("Cannot set Color Temperature values. The \"{}\" device does not support variable color temperature.".format(device.name))
					return
	
				# If the current brightness is below 6% and the requested
				#   brightness is 0, set the ramp rate to 0.
				if currentBrightness < 6 and brightness == 0:
					rampRate = 0
	
				# Send to Hue (Create JSON request based on whether brightness is zero or not).
				if brightness > 0:
					# Exclude transition time if needed.
					if device.pluginProps.get('noOnRampRate', False) and currentBrightness == 0:
						if theType == "hueGroup":
							# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
							requestData = json.dumps({"bri": brightness, "ct": temperature, "on": True})
						else:
							requestData = json.dumps({"bri": brightness, "ct": temperature, "on": True})
					else:
						if theType == "hueGroup":
							# The Hue bridge doesn't accept the colormode parameter, so don't send it if we're dealing with a group.
							requestData = json.dumps({"bri": brightness, "ct": temperature, "on": True, "transitiontime": int(rampRate)})
						else:
							requestData = json.dumps({"bri": brightness, "ct": temperature, "on": True, "transitiontime": int(rampRate)})
				else:
					# Exclude transition time if needed.
					if device.pluginProps.get('noOffRampRate', False):
						if theType == "hueGroup":
							requestData = json.dumps({"bri": brightness, "ct": temperature, "on": False})
						else:
							requestData = json.dumps({"bri": brightness, "ct": temperature, "on": False})
					else:
						if theType == "hueGroup":
							requestData = json.dumps({"bri": brightness, "ct": temperature, "on": False, "transitiontime": int(rampRate)})
						else:
							requestData = json.dumps({"bri": brightness, "ct": temperature, "on": False, "transitiontime": int(rampRate)})
	
				# Create the command based on whether this is a light or group device.
				if theType == "hueGroup":
					command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], theId)
				else:
					command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/lights/{}/state".format(ipAddress, self.hostIds[hubNumber], theId)
				if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"SEND is {}, {}".format(command, requestData) )
				try:
					self.setBridgeBusy(hubNumber, command,calledFrom="doColorTemperature")
					r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
					self.resetBridgeBusy(hubNumber, command, len(r.content))
				except requests.exceptions.Timeout:
					self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(23)".format(ipAddress, kTimeout))
					self.resetBridgeBusy(hubNumber, "", 0)
					return
				except requests.exceptions.ConnectionError:
					self._createBridgeSession(hubNumber, force=True)   # drop stale connection
					self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
					self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(24)".format(ipAddress))
					self.resetBridgeBusy(hubNumber, "", 0)
					return
				if logChanges or self.decideMyLog("ReadFromBridge"): self.indiLOG.log(sendLog,"Got response - {}".format(r.content) )
	
				# Update on Indigo
				if brightness > 0:
					# Log the change.
					tempBrightness = int(round(brightness * 100.0 / 255.0))
					# Compensate for rounding errors where it rounds down even though brightness is > 0.
					if tempBrightness == 0 and brightness > 0:
						tempBrightness = 1
					# Use originally submitted color temperature in the log version (if logging is enabled).
					if showLog:
						# Exclude mention of ramp rate if none was used.
						if device.pluginProps.get('noOnRampRate', False) and currentBrightness == 0:
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {} using color temperature  {}K".format( device.name, tempBrightness, colorTemp ))
						else:
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\"  to {} using color temperature  {}K.  at ramp rate  {} sec.".format( device.name, tempBrightness, colorTemp, rampRate / 10.0))
					self.updateDeviceState(device, [
						{'key': 'brightnessLevel', 'value': tempBrightness},
						{'key': 'brightness_on', 'value': tempBrightness},
					])
				else:
					# Log the change.
					if showLog:
						# Exclude mention of ramp rate if none was used.
						if device.pluginProps.get('noOffRampRate', False):
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off".format( device.name))
						else:
							if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" off, at ramp rate:{} sec".format( device.name,  rampRate / 10.0 ))
					self.updateDeviceState(device, [
						{'key': 'brightnessLevel', 'value': 0},
						{'key': 'brightness_on', 'value': 0},
					])
				# Update the color mode state and color temperature state.
				self.updateDeviceState(device, [
					{'key': 'colorMode', 'value': "ct"},
					{'key': 'colorTemp', 'value': colorTemp},
				])

		
			else:  # api v2
				mirek =  int(round(1000000.0/max(1000.,temperature)))  # t = 2000 -> mirek =500  temp =7000 --> mirek =  140
				if currentBrightness < 6:							rampRate = 0
				if brightness > 0:
					if device.pluginProps.get('noOnRampRate', False):	rampRate = 0
					requestData = {'color_temperature': {'mirek': mirek}, 'dimming': {'brightness': int(round(brightness * 100.0 / 255.0))}, "dynamics": { "duration": rampRate*100}, 'on': {'on':True} }
				else:
					# brightness 0 = turn the light off, like the V1 branch does
					if device.pluginProps.get('noOffRampRate', False):	rampRate = 0
					requestData = {'color_temperature': {'mirek': mirek}, "dynamics": { "duration": rampRate*100}, 'on': {'on':False} }
				if theType == "hueGroup":
					# V2 grouped_light silently ignores color_temperature when member lights are
					# in xy (color) mode — it does not auto-switch color mode the way V1 does.
					# Fan the command out to each member light individually so the mode switch happens.
					lightIds = set(device.states.get('lightIds', '').strip(',').split(','))
					remaining = set(lightIds)
					for devid in self.deviceCopiesFromIndigo:
						if not remaining: break
						dev = self.deviceCopiesFromIndigo[devid]
						if str(dev.states.get('bridge', '')) != hubNumber: continue
						id_v1 = dev.states.get('id_v1', '').split('/')
						if len(id_v1) != 3 or id_v1[1] != 'lights': continue
						if id_v1[2] not in lightIds: continue
						remaining.discard(id_v1[2])
						if dev.deviceTypeId in ['hueLivingWhites', 'hueOnOffDevice', 'relay']: continue
						self.prepHpptCallV2(hubNumber, dev, requestData)
					# Update group device states — the V2 fan-out doesn't trigger group SSE events
					self.updateDeviceState(device, [
						{'key': 'colorMode',        'value': "ct"},
						{'key': 'colorTemp',         'value': temperature,  'uiValue': "{}".format(int(temperature))},
						{'key': 'whiteTemperature',  'value': temperature,  'uiValue': "{}".format(int(temperature))},
					])
				else:
					self.prepHpptCallV2(hubNumber, device, requestData)

			
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)




	# Start Alert (Blinking)
	########################################
	def doAlert(self, device, alertType="lselect", showLog=True):
		"""
		Send an alert (blinking) command of the specified type to the Hue bridge via V1 or V2 API.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    alertType (str, default "lselect"): Hue alert type string (e.g. 'lselect' for long flash)
		    showLog (bool, default True): if True, log the command to the Indigo log

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting doAlert. alert: {}. Device: {}".format(alertType, device))
		# alertType:	Optional string.  String options are:
		#					lselect		: Long alert (default if nothing specified)
		#					select		: Short alert
		#					none		: Stop any running alerts
		try:
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:	sendLog = 20
			else: 										sendLog = self.sendDeviceUpdatesTo

			# Sanity check for an IP address
			if ipAddress is None:
				self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com")
				return
			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  

			if theType == 'hueAttributeController' or theType in kMotionSensorTypeIDs or theType in kTemperatureSensorTypeIDs or theType in kLightSensorTypeIDs or theType in kSwitchTypeIDs:
				# Attribute controllers and sensor devices don't support alert actions. Print the error in the Indigo log.
				self.doErrorLog("The \"{}\" device does not support Alert actions. Select a different Hue device.".format(device.name))
				return

			if self.apiVersion[hubNumber] == "1":
	
				requestData = json.dumps({"alert": alertType})
				# Create the command based on whether this is a light or group device.
				if theType == "hueGroup":
					command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], theId)
				else:
					command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/lights/{}/state".format(ipAddress, self.hostIds[hubNumber], theId)
				try:
					if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"SEND is {}, {}".format(command, requestData) )
					self.setBridgeBusy(hubNumber, command,calledFrom="doAlert")
					r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
					self.resetBridgeBusy(hubNumber, command, len(r.content))
				except requests.exceptions.Timeout:
					self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(25)".format(ipAddress, kTimeout))
					self.resetBridgeBusy(hubNumber, "", 0)
					return
				except requests.exceptions.ConnectionError:
					self._createBridgeSession(hubNumber, force=True)   # drop stale connection
					self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
					self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(26)".format(ipAddress))
					self.resetBridgeBusy(hubNumber, "", 0)
					return
				if logChanges or self.decideMyLog("ReadFromBridge"): self.indiLOG.log(sendLog,"Got response - {}".format(r.content) )

			else:  # apiv2 
				if alertType in ['select','lselect']:
					requestData = { 'alert':{'action':'breathe'}}
					self.prepHpptCallV2(hubNumber, device, requestData )


			# Log the change (if enabled).
			if showLog:
				if alertType == "select":
					if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" start short alert blink.".format(device.name))
				elif alertType == "lselect":
					if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" start long alert blink.".format(device.name))
				elif alertType == "none":
					if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" stop alert blink.".format(device.name))
			# Update the device state.
			self.updateDeviceState(device, 'alertMode', alertType)
			
			
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Set Effect Status
	########################################
	def doEffect(self, device, effect, showLog=True):
		"""
		Send a color effect (e.g. colorloop) command to the Hue bridge via V1 API.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    effect (str): Hue effect name string (e.g. 'colorloop')
		    showLog (bool, default True): if True, log the command to the Indigo log

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting doEffect. effect: {}. Device: {}".format(effect, device))
		# effect:		String specifying the effect to use.  Hue supported effects are:
		#					none		: Stop any current effect
		#					colorloop	: Cycle through all hues at current brightness/saturation.
		#				Other effects may be supported by Hue with future firmware updates.
		try:
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			if not paired: return
			logChanges = (self.pluginPrefs['logAnyChanges'] == "yes") or self.trackSpecificDevice == device.id or (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == device.id:	sendLog = 20
			else: 										sendLog = self.sendDeviceUpdatesTo


			# Sanity check for an IP address
			if ipAddress is None:
				self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com")
				return

			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  

			# Submit to Hue
			requestData = json.dumps({"effect": effect})
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"data to be send:{}".format(requestData) )
			# Create the command based on whether this is a light or group device.
			if theType == "hueGroup":
				command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], theId)
			else:
				command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/lights/{}/state".format(ipAddress, self.hostIds[hubNumber], theId)
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"URL: " + command)
			try:
				self.setBridgeBusy(hubNumber, command,calledFrom="doEffect")
				r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
				self.resetBridgeBusy(hubNumber, command, len(r.content))
			except requests.exceptions.Timeout:
				self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(27)" .format(ipAddress, kTimeout))
				self.resetBridgeBusy(hubNumber, "", 0)
				return
			except requests.exceptions.ConnectionError:
				self._createBridgeSession(hubNumber, force=True)   # drop stale connection
				self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
				self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(28)".format(ipAddress))
				self.resetBridgeBusy(hubNumber, "", 0)
				return
			if str(r.content).find("success") == -1: self.indiLOG.log(40,"set effect failure: - {}".format(r.content) )
			elif logChanges or self.decideMyLog("ReadFromBridge"): self.indiLOG.log(sendLog,"Got response - {}".format(r.content) )
			# Log the change (if enabled).
			if showLog:
				if logChanges: self.indiLOG.log(sendLog,"Sent Hue Lights  \"{}\" set effect to \"{}\"".format(device.name, effect))
			# Update the device state.
			self.updateDeviceState(device, 'effect', effect)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return


	# Recall a Hue Scene
	########################################
	def doScene(self, groupId="0", sceneId="", hubNumber = "0", showLog=True):
		"""
		Activate a Hue scene on a specified group by sending HTTP PUT to the V1 API groups action endpoint.

		Args:
		    groupId (str, default "0"): the Hue group ID string
		    sceneId (str, default ""): the Hue scene ID string
		    hubNumber (str, default "0"): the bridge/hub number key (e.g. '0', '1')
		    showLog (bool, default True): if True, log the command to the Indigo log

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting doScene. groupId: {}, sceneId: {}.".format(groupId, sceneId))
		# groupId:		String. Group ID (numeral) on Hue bridge on which to apply the scene.
		# sceneId:		String. Scene ID on Hue bridge of scene to be applied to the group.

		# The Hue bridge behavior is to apply the scene to all members of the group that are
		#   also members of the scene.  If a group is selected that has no lights that are
		#   also part of the scene, nothing will happen when the scene is activated.  The
		#   build-in Hue group 0 is the set of all Hue lights, so if the scene is applied
		#   to group 0, all lights that are part of the scene will be affected.

		# Sanity check for an IP address
		try:
			ipAddress = self.ipAddresses[hubNumber]
			if ipAddress is None:
				self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com")
				return

			# Make sure a scene ID was sent.
			if sceneId == "":
				self.doErrorLog("No scene selected. Check settings for this action and select a scene to recall.")
				return
			else:
				# Let's get more scene information.
				sceneName = self.allV1Data[hubNumber]['scenes'][sceneId]['name']
				sceneOwner = self.allV1Data[hubNumber]['scenes'][sceneId]['owner']
				if sceneOwner in self.allV1Data[hubNumber]['users'] :
					userName = self.allV1Data[hubNumber]['users'][sceneOwner]['name'].replace("#", " app on ")
				else:
					userName = " (a removed scene creator)"

			# If the group isn't the default group ID 0, get more group info.
			groupId = str(groupId)	# tolerate int 0 from callers; groups dict is keyed by strings
			if groupId != "0":
				groupName = self.allV1Data[hubNumber]['groups'][groupId]['name']
			else:
				groupName = "all hue lights"


			# Create the JSON object and send the command to the bridge.
			requestData = json.dumps({"scene": sceneId})
			# Create the command.
			command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], groupId)
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Sending URL request: {}".format(command) )

			try:
				self.setBridgeBusy(hubNumber, command,calledFrom="doScene")
				r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
				self.resetBridgeBusy(hubNumber, command, len(r.content))

			except requests.exceptions.Timeout:
				self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(29)".format(ipAddress, kTimeout))
				self.resetBridgeBusy(hubNumber, "", 0)
				return

			except requests.exceptions.ConnectionError:
				self._createBridgeSession(hubNumber, force=True)   # drop stale connection
				self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
				self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(30)".format(ipAddress))
				self.resetBridgeBusy(hubNumber, "", 0)
				return

			if self.decideMyLog("ReadFromBridge"): self.indiLOG.log(10,"Got response - {}".format(r.content) )
			# Show the log (if enabled).
			if showLog:
				self.indiLOG.log(20,"\"{}\" scene from \"{}\" recalled for \"{}\"".format(sceneName, userName, groupName ))

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Update Light, Group, Scene and Sensor Lists
	########################################
	def updateAllHueListsForce(self, autocreate=True):
		"""
		Force an immediate refresh of all Hue data by resetting all HTTP timing variables and stopping listeners.

		Args:
		    autocreate (bool, default True): if True, auto-create new Indigo devices for discovered Hue devices

		Returns:
		    None
		"""
		self.lastTimeFor['getHueConfig'] = 0
		for hubNumber in self.ipAddresses:
			if not self.hubIsEnabled[hubNumber]: continue
			for xx in self.lastTimeHTTPGet[hubNumber]:
				self.lastTimeHTTPGet[hubNumber][xx] = 0
			if hubNumber in self.listenThread:
				self.listenThread[hubNumber]['status'] = "stop"
		self.updateAllHueLists()
		
	# Update Light, Group, Scene and Sensor Lists
	########################################
	def updateAllHueLists(self, autocreate=True):
		"""
		Refresh IP addresses from preferences and trigger a full Hue configuration fetch if the interval has elapsed.

		Args:
		    autocreate (bool, default True): if True, auto-create new Indigo devices for discovered Hue devices

		Returns:
		    None
		"""
		# This function is generally only used as a callback method for the
		#    Plugins -> Hue Lights -> Reload Hue bridge Config menu item, but can
		#    be used to force a reload of everything from the Hue bridge.


		if time.time() - self.lastTimeFor['getHueConfig'] < self.deltaRefresh['getHueConfig'] : return

		# Do we have a unique Hue username (a.k.a. key or host ID)?
		try:
			if self.hostIds == {"0":""}:
				self.hostIds = {"0": self.hostId}

			for hubNumber in  self.hostIds:
				if not self.hubIsEnabled[hubNumber]: continue
				hueUsername = self.hostIds[hubNumber]
				if hueUsername is None:
					self.indiLOG.log(30,"Plugin does not seem to be paired with the Hue bridge:{}".format(hubNumber))

			# Get the entire Hue bridge configuration and report the results.

			# Sanity check for an IP address
			## old if only one hub, expaned to option of having multiple hubs
			oldVersionipAddress = self.pluginPrefs.get('address', None)
			tempIP= json.loads(self.pluginPrefs.get('addresses', '{"0":""}'))

			if tempIP == {'0':''} and oldVersionipAddress is not None:
				tempIP['0'] = oldVersionipAddress

			try:
				for hubNumber in copy.copy(tempIP):
					if not self.hubIsEnabled[hubNumber]: continue
					if hubNumber not in khubNumbersAvailable: continue
					if tempIP[hubNumber] is None:
						self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com.")
						del tempIP[hubNumber]
						continue

					if not self.isvalidIP(tempIP[hubNumber]):
						self.doErrorLog("IP address\"{}\" set for the Hue bridge is not valid, please set in config,".format(tempIP))
						del tempIP[hubNumber]
						continue

			except Exception:
				self.indiLOG.log(40,"", exc_info=True)
			self.ipAddresses = copy.copy(tempIP)
			self.pluginPrefs['addresses'] = json.dumps(self.ipAddresses)


			for hubNumber in copy.copy(self.hostIds):
				if not self.hubIsEnabled[hubNumber]: continue
				if hubNumber not in self.ipAddresses:
					del self.hostIds[hubNumber]
					self.pluginPrefs['hostIds'] = json.dumps(self.hostIds)

			self.pluginPrefs['hubVersion'] = json.dumps(self.hubVersion)
			self.pluginPrefs['apiVersion'] = json.dumps(self.apiVersion)

			# Get the entire configuration from the Hue bridge.
			#self.indiLOG.log(20,"start get hueconfig")
			self.getHueConfig(calledFrom="updateAllHueLists",autocreate=autocreate)
			#self.indiLOG.log(20,"finish get hueconfig")

			if self.pluginState == "init":
				self.printHueData({'sortBy':'', 'whatToPrint':'shortBridgeInfo'},"")
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

		return

	# getRampRate
	########################################
	def getRampRate(self, device, rampRate):
		"""
		Return the ramp rate in tenths of a second from device properties or the provided value.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    rampRate (float): transition time in seconds (-1 uses the device default)

		Returns:
		    float: ramp rate in seconds to use for the transition
		"""
		# If a rampRate wasn't specified (default of -1 assigned), use the default.
		#   (rampRate should be a float expressing transition time in seconds. Precission
		#   is limited to one-tenth seconds.
		if rampRate == -1:
			try:
				# Check for a blank default ramp rate.
				rampRate = device.pluginProps.get('rate', "")
				if rampRate == "":
					rampRate = 5
				else:
					# For user-friendliness, the rampRate provided in the device
					#   properties (as entered by the user) is expressed in fractions
					#   of a second (0.5 = 0.5 seconds, 10 = 10 seconds, etc), so
					#   it must be converted to 10th seconds here.
					rampRate = int(round(float(device.pluginProps['rate']) * 10))  # api v2 rate *=100  is in msecs
			except Exception:
				self.indiLOG.log(40,"Default ramp rate could not be obtained", exc_info=True)
				rampRate = 5
		else:
			rampRate = int(round(float(rampRate) * 10))
		return rampRate
	
	########################################
	# Action Handling Methods
	########################################
	# Start (or Stop if already) Brightening
	########################################
	def startStopBrightening(self, action, device):
		"""
		Toggle continuous brightening for a device, adding it to or removing it from the brightening list.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		try:
			# Catch if no device was passed in the action call.
			if device is None:
				self.doErrorLog("No device was selected for the \"{}\" action. Please edit the action and select a Hue Light device.".format(action.name))
				return
			# Catch if the device is an on/off only device.
			if not  device.pluginProps.get('isDimmerDevice', False):
					self.doErrorLog("startStopBrightening \"{}\" is not a dimmable device".format(device.name))
					return

			if self.decideMyLog("Init"): self.indiLOG.log(10,"startStopBrightening: device: {}, action:\n{}".format(device.name, action))
			# Make sure the device is in the deviceList.
			if device.id in self.deviceList:

				# First, remove from the dimmingList if it's there.
				if device.id in self.dimmingList:
					# Log the event to Indigo log.
					self.indiLOG.log(20,"Sent Hue Lights  \"{}\" stop dimming".format(device.name))
					# Remove from list.
					self.dimmingList.remove(device.id)

				# Now remove from brighteningList if it's in the list and add if not.
				if device.id in self.brighteningList:
					# Log the event to Indigo log.
					self.indiLOG.log(20,"Sent Hue Lights  \"{}\" stop brightening".format(device.name))
					# Remove from list.
					self.brighteningList.remove(device.id)
					# Get the bulb status
					self.getBulbStatus(device.id)
					# Log the new brightnss.
					self.indiLOG.log(20,"Sent Hue Lights  \"{}\" status request (received: {})".format( device.name, device.states['brightnessLevel']))
				else:
					# Only begin brightening if current brightness is less than 100%.
					if device.states['brightnessLevel'] < 100:
						# Log the event in Indigo log.
						self.indiLOG.log(20,"Sent Hue Lights  \"{}\" start brightening".format(device.name))
						# Add to list.
						self.brighteningList.append(device.id)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

		return


	# Start (or Stop if already) Dimming
	########################################
	def startStopDimming(self, action, device):
		"""
		Toggle continuous dimming for a device, adding it to or removing it from the dimming list.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		# Catch if no device was passed in the action call.
		try:
			if device is None:
				self.doErrorLog("No device was selected for the \"{}\" action. Please edit the action and select a Hue Light device.".format(action.name))
				return
			# Catch if the device is an on/off only device.
			if not  device.pluginProps.get('isDimmerDevice', False):
					self.doErrorLog("startStopDimming \"{}\" is not a dimmable device".format(device.name))
					return

			if self.decideMyLog("Init"): self.indiLOG.log(10,"startStopDimming: device: {}, action:\n{}".format(device.name, action))
			# Make sure the device is in the deviceList.
			if device.id in self.deviceList:
				# First, remove from brighteningList if it's there.
				if device.id in self.brighteningList:
					# Log the event to Indigo log.
					self.indiLOG.log(20,"Sent Hue Lights  \"{}\" stop brightening".format(device.name))
					# Remove from list.
					self.brighteningList.remove(device.id)

				# Now remove from dimmingList if it's in the list and add if not.
				if device.id in self.dimmingList:
					# Log the event to Indigo log.
					self.indiLOG.log(20,"Sent Hue Lights  \"{}\" stop dimming".format(device.name))
					# Remove from list.
					self.dimmingList.remove(device.id)
					# Get the bulb status
					self.getBulbStatus(device.id)
					# Log the new brightnss.
					self.indiLOG.log(20,"Sent Hue Lights  \"{}\" status request (received: {})".format(device.name, device.states['brightnessLevel']))
				else:
					# Only begin dimming if current brightness is greater than 0%.
					if device.states['brightnessLevel'] > 0:
						# Log the event in Indigo log.
						self.indiLOG.log(20,"Sent Hue Lights  \"{}\" start dimming".format(device.name))
						# Add to list.
						self.dimmingList.append(device.id)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

		return


	# Stop Brightening and Dimming
	########################################
	def stopBrighteningAndDimming(self, action, device):
		"""
		Remove a device from both brightening and dimming lists, stopping any continuous ramping.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		# Catch if no device was passed in the action call.
		try:
			if device is None:
				self.doErrorLog("No device was selected for the \"{}\" action. Please edit the action and select a Hue Light device.".format(action))
				return
			# Catch if the device is an on/off only device.
			if not device.pluginProps.get('isDimmerDevice', False):
					self.doErrorLog("stopBrighteningAndDimming \"{}\" is not a dimmable device".format(device.name))
					return

			if self.decideMyLog("Init"): self.indiLOG.log(10,"stopBrighteningAndDimming: device: {}, action:\n{}".format(device.name, action))
			# Make sure the device is in the deviceList.
			if device.id in self.deviceList:
				# First, remove from brighteningList if it's there.
				if device.id in self.brighteningList:
					# Log the event to Indigo log.
					self.indiLOG.log(20,"Sent Hue Lights  \"{}\" stop brightening".format(device.name))
					# Remove from list.
					self.brighteningList.remove(device.id)

				# Now remove from dimmingList if it's in the list.
				if device.id in self.dimmingList:
					# Log the event to Indigo log.
					self.indiLOG.log(20,"Sent Hue Lights  \"{}\" stop dimming".format(device.name))
					# Remove from list.
					self.dimmingList.remove(device.id)
					# Get the bulb status
					self.getBulbStatus(device.id)
					# Log the new brightness.
					self.indiLOG.log(20,"Sent Hue Lights  \"{}\" status request (received: {})".format(device.name, device.states['brightnessLevel']))
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

		return


	# Set Brightness
	########################################
	def setBrightness(self, action, device):
		"""
		Validate the brightness source and value from action props, then call doBrightness.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"setBrightness: device:\"{}\", action:\n{}".format(device.name, action))
		try:
			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  

			if not device.pluginProps.get('isDimmerDevice', False):
				self.doErrorLog("setBrightness \"{}\" is not a dimmable device".format(device.name))
				return

			brightnessSource = action.props.get('brightnessSource', False)
			brightness = action.props.get('brightness', False)
			brightnessVarId = action.props.get('brightnessVariable', False)
			brightnessDevId = action.props.get('brightnessDevice', False)
			useRateVariable = action.props.get('useRateVariable', False)
			rate = action.props.get('rate', False)
			rateVarId = action.props.get('rateVariable', False)


			# Validate the action properties.
			if not brightnessSource:
				# The dimmer level source wasn't specified. Try to figure out
				#   the intended source based on passed data in the action call.
				if brightness.__class__ != bool:
					brightnessSource = "custom"
				elif brightnessVarId:
					brightnessSource = "variable"
				elif brightnessDevId:
					brightnessSource = "dimmer"
				else:
					self.doErrorLog("No brightness source information was provided.")
					return

			if brightnessSource == "custom":
				if not brightness and brightness.__class__ != int:
					self.doErrorLog("No brightness level was specified.")
					return
				else:
					try:
						brightness = int(brightness)
						if brightness < 0 or brightness > 100:
							self.doErrorLog("Brightness level {} is outside the acceptable range of 0 to 100.".format(brightness))
							return
					except ValueError:
						self.doErrorLog("Brightness level \"{}\" is invalid. Brightness values can only contain numbers.".format(brightness))
						return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Brightness (source: custom): {}, class: {}".format(brightness, brightness.__class__))

			elif brightnessSource == "variable":
				if not brightnessVarId:
					self.doErrorLog("No variable containing the brightness level was specified.")
					return
				else:
					try:
						brightnessVar = indigo.variables[int(brightnessVarId)]
						# Embedding float method inside int method allows for fractional
						#   data but just drops everything after the decimal.
						brightness = int(float(brightnessVar.value))
						if brightness < 0 or brightness > 100:
							self.doErrorLog("Brightness level {} found in variable \"{}\" is outside the acceptable range of 0 to 100.".format(brightness, brightnessVar.name))
							return
					except ValueError:
						self.doErrorLog("Brightness level \"{}\" found in variable \"{}\" is invalid. Brightness values can only contain numbers.".format(brightnessVar.value, brightnessVar.name))
						return
					except IndexError:
						self.doErrorLog("The specified variable (ID:{}) does not exist in the Indigo database.".format(brightnessVarId))
						return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Brightness (source: variable):{} , class:{} ".format(brightnessVarId, brightness.__class__))

			elif brightnessSource == "dimmer":
				if not brightnessDevId:
					self.doErrorLog("No dimmer was specified as the brightness level source.")
					return
				else:
					# See if the submitted value is a device ID or a device name.
					try:
						brightnessDevId = int(brightnessDevId)
						# Value is a device ID number.
					except ValueError:
						try:
							brightnessDevId = indigo.devices[brightnessDevId].name
							# Value is a device name.
						except KeyError:
							self.doErrorLog("No device with the name \"{}\" could be found in the Indigo database.".format(brightnessDevId))
							return
					try:
						brightnessDev = indigo.devices[brightnessDevId]
						brightness = int(brightnessDev.states.get('brightnessLevel', None))
						if brightness is None:
							# Looks like this isn't a dimmer after all.
							self.doErrorLog("Device \"{}\" does not appear to be a dimmer. Only dimmers can be used as brightness sources.".format(brightnessDev.name))
							return
						elif brightness < 0 or brightness > 100:
							self.doErrorLog("Brightness level {} of device \"{}\" is outside the acceptable range of 0 to 100.".format(brightness, brightnessDev.name))
							return
					except ValueError:
						self.doErrorLog("The device \"{}\" does not have a brightness level. Please ensure that the device is a dimmer.".format(brightnessDev.name))
						return
					except KeyError:
						self.doErrorLog("The specified device (ID:{}) does not exist in the Indigo database.".format(brightnessDevId))
						return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Brightness (source: other dimmer): {}, class: {}".format(brightness, brightness.__class__))

			else:
				self.doErrorLog("Unrecognized brightness source \"{}\". Valid brightness sources are \"custom\", \"variable\", and \"dimmer\".".format(brightnessSource))
				return

			if not useRateVariable:
				if not rate and rate.__class__ == bool:
					self.doErrorLog("No ramp rate was specified.")
					return
				else:
					try:
						rate = float(rate)
						if rate < 0 or rate > 540:
							self.doErrorLog("Ramp rate value \"{}\" is outside the acceptible range of 0 to 540.".format(rate))
							return
					except ValueError:
						self.doErrorLog("Ramp rate value \"{}\" is an invalid value. Ramp rate values can only contain numbers.".format(rate))
						return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Rate: {}" .format(rate))

			else:
				if not rateVarId:
					self.doErrorLog("No variable containing the ramp rate time was specified.")
					return
				else:
					try:
						# Make sure rate is set to ""
						rate = ""
						rateVar = indigo.variables[int(rateVarId)]
						rate = float(rateVar.value)
						if rate < 0 or rate > 540:
							self.doErrorLog("Ramp rate value \"{}\" found in variable \"{}\" is outside the acceptible range of 0 to 540.".format(rate, rateVar.name))
							return
					except ValueError:
						self.doErrorLog("Ramp rate value \"{}\" found in variable \"{}\" is an invalid value. Ramp rate values can only contain numbers.".format(rate, rateVar.name))
						return
					except IndexError:
						self.doErrorLog("The specified variable (ID:{}) does not exist in the Indigo database.".format(rateVarId))
						return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Rate: {}".format(rate))


			# Send the command.
			self.doBrightness(device, int(round(brightness * 255.0 / 100.0)), rate)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Set RGB Level Action
	########################################
	def setRGB(self, action, device):
		"""
		Validate RGB values and ramp rate from action props, then call doRGB.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"setRGB: device:\"{}\", action:\n{}".format(device.name, action))
		try:
			red = action.props.get('red', 0)
			green = action.props.get('green', 0)
			blue = action.props.get('blue', 0)
			useRateVariable = action.props.get('useRateVariable', False)
			rampRate = action.props.get('rate', -1)
			rateVarId = action.props.get('rateVariable', False)

			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  

			if not device.pluginProps.get('isDimmerDevice', False):
					self.doErrorLog("setRGB \"{}\" is not a dimmable device".format(device.name))
					return

			try:
				red = int(red)
			except ValueError:
				self.doErrorLog("Red color value specified for \"{}\" is invalid.".format(device.name))
				return

			try:
				green = int(green)
			except ValueError:
				self.doErrorLog("Green color value specified for \"{}\" is invalid.".format(device.name))
				return

			try:
				blue = int(blue)
			except ValueError:
				self.doErrorLog("Blue color value specified for \"{}\" is invalid.".format(device.name))
				return

			if not useRateVariable:
				# Not using variable, so they've specificed a ramp rate.
				if rampRate == "" or rampRate == -1:
					# No ramp rate was specificed. Use the device's default rate, or 0.5.
					rampRate = device.pluginProps.get('rate', 0.5)
					# Devices can have an empty string for the default ramp rate.
					#   Catch this and use a default rate of 0.5 seconds if empty.
					if rampRate == "":
						rampRate = 0.5

				try:
					rampRate = float(rampRate)
					if rampRate < 0 or rampRate > 540:
						self.doErrorLog("Ramp rate value \"{}\" is outside the acceptible range of 0 to 540.".format(rampRate))
						return
				except ValueError:
					self.doErrorLog("Ramp rate value \"{}\" is an invalid value. Ramp rate values can only contain numbers.".format(rampRate))
					return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Rate: {}".format(rampRate))

			else:
				# We're using a ramp rate variable.
				if not rateVarId:
					# No ramp rate variable was specified.
					self.doErrorLog("No variable containing the ramp rate time was specified.")
					return
				else:
					# A ramp rate variable was specified.
					try:
						rateVar = indigo.variables[int(rateVarId)]
						rampRate = rateVar.value
						rampRate = float(rampRate)
						if rampRate < 0 or rampRate > 540:
							self.doErrorLog("Ramp rate value \"{}\" found in variable \"{}\" is outside the acceptible range of 0 to 540.".format(rampRate, rateVar.name ))
							return
					except ValueError:
						self.doErrorLog("Ramp rate value \"{}\" found in variable \"{}\" is an invalid value. Ramp rate values can only contain numbers.".format(rampRate, rateVar.name ))
						return
					except IndexError:
						self.doErrorLog("The specified variable (ID:{}) does not exist in the Indigo database.".format(rateVarId ))
						return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Rate: {}".format(rampRate))

			# Determine the brightness based on the highest RGB value (to save in device props).
			brightness = red
			if blue > brightness:
				brightness = blue
			elif green > brightness:
				brightness = green


			# Send the command.
			self.doRGB(device, red, green, blue, rampRate)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Set HSB Action
	########################################
	def setHSB(self, action, device):
		"""
		Validate hue, saturation, and brightness values from action props, then call doHSB.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"setHSB: device:\"{}\", action:\n{}".format(device.name, action))
		try:
			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  

			if not device.pluginProps.get('isDimmerDevice', False):
					self.doErrorLog("setHSB \"{}\" is not a dimmable device".format(device.name))
					return

			hue = action.props.get('hue', 0)
			saturation = action.props.get('saturation', 0)
			brightnessSource = action.props.get('brightnessSource', "custom")
			brightness = action.props.get('brightness', False)
			brightnessVariable = action.props.get('brightnessVariable', False)
			brightnessDevice = action.props.get('brightnessDevice', False)
			useRateVariable = action.props.get('useRateVariable', False)
			rampRate = action.props.get('rate', -1)
			rateVarId = action.props.get('rateVariable', False)


			try:
				hue = float(hue)
			except ValueError:
				# The float() cast above might fail if the user didn't enter a number:
				self.doErrorLog("Set Hue, Saturation, Brightness for device \"{}\" -- invalid hue value (must range 0-360)".format(device.name))
				return

			try:
				saturation = int(saturation)
			except ValueError:
				# The int() cast above might fail if the user didn't enter a number:
				self.doErrorLog("Set Hue, Saturation, Brightness for device \"{}\" -- invalid saturation value (must range 0-100)".format(device.name))
				return

			if brightnessSource == "custom":
				# Using an entered brightness value.
				if brightness:
					try:
						brightness = int(brightness)
					except ValueError:
						self.doErrorLog("Invalid brightness value \"{}\" specified for device \"{}\". Value must be in the range 0-100.".format(brightness, device.name))
						return

					# Make sure the brightness specified in the variable is sane.
					if brightness < 0 or brightness > 100:
						self.doErrorLog("Brightness value \"{}\" for device \"{}\" is outside the acceptible range of 0 to 100.".format(brightness, device.name))
						return
				else:
					brightness = device.states['brightnessLevel']
			elif brightnessSource == "variable":
				if brightnessVariable:
					# Action properties are passed as strings. Variable and device IDs are integers
					# so we need to convert the variable ID passed in brightnessVariable to an integer.
					brightnessVariable = int(brightnessVariable)
					try:
						brightness = int(indigo.variables[brightnessVariable].value)
					except ValueError:
						self.doErrorLog("Brightness value \"{}\" specified in variable \"{}\" for device \"{}\" is invalid.".format(indigo.variables[brightnessVariable].value , indigo.variables[brightnessVariable].name, device.name))
						return
					except IndexError:
						self.doErrorLog("The brightness source variable (ID:{}) does not exist in the Indigo database.".format(brightnessVariable))
						return

					# Make sure the brightness specified in the variable is sane.
					if brightness < 0 or brightness > 100:
						self.doErrorLog("Brightness value \"{}\" specified in variable \"{}\" is outside the acceptible range of 0 to 100.".format(brightness , indigo.variables[brightnessVariable].name))
						return
				else:
					brightness = device.states['brightnessLevel']
			elif brightnessSource == "dimmer":
				if brightnessDevice:
					# Action properties are passed as strings. Variable and device IDs are integers
					# so we need to convert the device ID passed in brightnessDevice to an integer.
					brightnessDevice = int(brightnessDevice)
					try:
						brightness = int(indigo.devices[brightnessDevice].states['brightnessLevel'])
					except ValueError:
						self.doErrorLog("The brightness \"{}\" of the selected source device \"{}\" is invalid.".format(indigo.devices[brightnessDevice].states['brightnessLevel']  , indigo.devices[brightnessDevice].name ))
						return
					except IndexError:
						self.doErrorLog("The brightness source device (ID:{}) does not exist in the Indigo database.".format(brightnessDevice))
						return
				else:
					brightness = device.states['brightnessLevel']

			if not useRateVariable:
				# Not using variable, so they've specified a ramp rate.
				if rampRate == "" or rampRate == -1:
					# No ramp rate was specificed. Use the device's default rate, or 0.5.
					rampRate = device.pluginProps.get('rate', 0.5)
					# Devices can have an empty string for the default ramp rate.
					#   Catch this and use a default rate of 0.5 seconds if empty.
					if rampRate == "":
						rampRate = 0.5

				try:
					rampRate = float(rampRate)
					if rampRate < 0 or rampRate > 540:
						self.doErrorLog("Ramp rate value \"{}\" is outside the acceptable range of 0 to 540.".format(rampRate))
						return
				except ValueError:
					self.doErrorLog("Ramp rate value \"{}\" is an invalid value. Ramp rate values can only contain numbers.".format(rampRate))
					return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Rate: {}".format(rampRate))

			else:
				# We're using a ramp rate variable.
				if not rateVarId:
					# No ramp rate variable was specified.
					self.doErrorLog("No variable containing the ramp rate time was specified.")
					return
				else:
					# A ramp rate variable was specified.
					try:
						rateVar = indigo.variables[int(rateVarId)]
						rampRate = rateVar.value
						rampRate = float(rampRate)
						if rampRate < 0 or rampRate > 540:
							self.doErrorLog("Ramp rate value \"{}\" found in variable \"{}\" is outside the acceptable range of 0 to 540.".format(rampRate, rateVar.name ))
							return
					except ValueError:
						self.doErrorLog("Ramp rate value \"{}\" found in variable \"{}\" is an invalid value. Ramp rate values can only contain numbers.".format(rampRate, rateVar.name ))
						return
					except IndexError:
						self.doErrorLog("The specified variable (ID:{}) does not exist in the Indigo database.".format(rateVarId))
						return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Rate: {}".format(rampRate))

			# Scale these values to match Hue
			brightness = int(ceil(brightness * 255.0 / 100.0))
			saturation = int(ceil(saturation * 255.0 / 100.0))
			hue = int(round(hue * 182.0))

			# Send the command.
			self.doHSB(device, hue, saturation, brightness, rampRate)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Set xyY Action
	########################################
	def setXYY(self, action, device):
		"""
		Validate xyY chromaticity values from action props, then call doXYY.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"setXYY called. device:\"{}\", action:\n{}".format(device.name, action))
		try:
			# Act based on device type.

			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  

			if not device.pluginProps.get('isDimmerDevice', False):
					self.doErrorLog("setXYY \"{}\" is not a dimmable device".format(device.name))
					return

			colorX = action.props.get('xyy_x', 0.0)
			colorY = action.props.get('xyy_y', 0.0)
			brightness = action.props.get('xyy_Y', 0)
			useRateVariable = action.props.get('useRateVariable', False)
			rampRate = action.props.get('rate', -1)
			rateVarId = action.props.get('rateVariable', False)


			try:
				colorX = float(colorX)
			except ValueError:
				# The float() cast above might fail if the user didn't enter a number:
				self.doErrorLog("Set chromatisety x, y, and Y values for the device \"{}\" -- invalid x value (must be in the range of 0.0-1.0)".format(device.name))
				return

			try:
				colorY = float(colorY)
			except ValueError:
				# The float() cast above might fail if the user didn't enter a number:
				self.doErrorLog("Set chromatisety x, y, and Y values for the device \"{}\" -- invalid y value (must be in the range of 0.0-1.0)".format(device.name))
				return

			try:
				brightness = float(brightness)
			except ValueError:
				# The float() cast above might fail if the user didn't enter a number:
				self.doErrorLog("Set chromatisety x, y, and Y values for the device \"{}\" -- invalid Y value of \"{}\" (must be in the range of 0.0-1.0)".format(device.name, brightness))
				return

			if not useRateVariable:
				# Not using variable, so they've specified a ramp rate.
				if rampRate == "" or rampRate == -1:
					# No ramp rate was specified. Use the device's default rate, or 0.5.
					rampRate = device.pluginProps.get('rate', 0.5)
					# Devices can have an empty string for the default ramp rate.
					#   Catch this and use a default rate of 0.5 seconds if empty.
					if rampRate == "":
						rampRate = 0.5

				try:
					rampRate = float(rampRate)
					if rampRate < 0 or rampRate > 540:
						self.doErrorLog("Ramp rate value \"{}\" is outside the acceptable range of 0 to 540.".format(rampRate))
						return
				except ValueError:
					self.doErrorLog("Ramp rate value \"{}\" is an invalid value. Ramp rate values can only contain numbers.".format(rampRate))
					return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Rate: {}".format(rampRate))

			else:
				# We're using a ramp rate variable.
				if not rateVarId:
					# No ramp rate variable was specified.
					self.doErrorLog("No variable containing the ramp rate time was specified.")
					return
				else:
					# A ramp rate variable was specified.
					try:
						rateVar = indigo.variables[int(rateVarId)]
						rampRate = rateVar.value
						rampRate = float(rampRate)
						if rampRate < 0 or rampRate > 540:
							self.doErrorLog("Ramp rate value \"{}\" found in variable \"{}\" is outside the acceptable range of 0 to 540.".format(rampRate, rateVar.name ))
							return
					except ValueError:
						self.doErrorLog("Ramp rate value \"{}\" found in variable \"{}\" is an invalid value. Ramp rate values can only contain numbers.".format(rampRate, rateVar.name ))
						return
					except IndexError:
						self.doErrorLog("The specified variable (ID:{}) does not exist in the Indigo database.".format(rateVarId))
						return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Rate: {}".format(rampRate))

			# Scale the brightness values to match Hue system requirements.
			brightness = int(ceil(brightness * 255.0))


			# Send the command.
			self.doXYY(device, colorX, colorY, brightness, rampRate)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Set Color Temperature Action
	########################################
	def setColorTemperature(self, action, device):
		"""
		Validate temperature and brightness from action props and presets, then call doColorTemperature.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"setColorTemperature: device:\"{}\", action:\n{}".format(device.name, action))
		try:
			if not device.pluginProps.get('isDimmerDevice', False):
					self.doErrorLog("setColorTemperature \"{}\" is not a dimmable device".format(device.name))
					return
					
			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  

			# Get the Hue "color recipe" selection. Use "custom" if not specified.
			#   (The use of the property name "preset" pre-dates the implementation
			#   of the Save and Recall Preset functions within the plugin.  The
			#   term "preset" was originally used in the Hue app distributed by
			#   Phillips, who've since decided to call them "recipes."  Now it's
			#   just confusing).
			preset = action.props.get('preset', "custom")
			temperatureSource = action.props.get('temperatureSource', "custom")
			temperature = action.props.get('temperature', 2800)
			temperatureVariable = action.props.get('temperatureVariable', False)
			brightnessSource = action.props.get('brightnessSource', "custom")
			brightness = action.props.get('brightness', False)
			brightnessVariable = action.props.get('brightnessVariable', False)
			brightnessDevice = action.props.get('brightnessDevice', False)
			useRateVariable = action.props.get('useRateVariable', False)
			rampRate = action.props.get('rate', -1)
			rateVarId = action.props.get('rateVariable', False)


			if preset == "custom":
				# Using a custom color recipe (temperature/brightness combination).
				if temperatureSource == "custom":
					try:
						temperature = int(temperature)
					except ValueError:
						# The int() cast above might fail if the user didn't enter a number:
						self.doErrorLog("Invalid color temperature specified for device \"{}\".  Value must be in the range 2000 to 6500.".format(device.name))
						return
				elif temperatureSource == "variable":
					if temperatureVariable:
						# Action properties are passed as strings. Variable and device IDs are integers
						# so we need to convert the variable ID passed in brightnessVariable to an integer.
						temperatureVariable = int(temperatureVariable)
						try:
							temperature = int(indigo.variables[temperatureVariable].value)
						except ValueError:
							self.doErrorLog("Invalid color temperature value \"{}\" found in source variable \"{}\" for device \"{}\".".format(indigo.variables[temperatureVariable].value, indigo.variables[temperatureVariable].name , device.name))
							return

						# Make sure the color temperature specified in the variable is sane.
						if temperature < 2000 or temperature > 6500:
							self.doErrorLog("Color temperature value \"{}\" found in source variable \"{}\" for device \"{}\" is outside the acceptable range of 2000 to 6500." .format(temperature, indigo.variables[temperatureVariable].name , device.name))
							return
					else:
						temperature = device.states['colorTemp']

				if brightnessSource == "custom":
					# Using an entered brightness value.
					if brightness:
						try:
							brightness = int(brightness)
						except ValueError:
							self.doErrorLog("Invalid brightness value \"{}\" specified for device \"{}\". Value must be in the range 0-100.".format(brightness, device.name))
							return

						# Make sure the brightness specified in the variable is sane.
						if brightness < 0 or brightness > 100:
							self.doErrorLog("Brightness value \"{}\" for device \"{}\" is outside the acceptable range of 0 to 100.".format(brightness, device.name))
							return
					else:
						brightness = device.states['brightnessLevel']
				elif brightnessSource == "variable":
					if brightnessVariable:
						# Action properties are passed as strings. Variable and device IDs are integers
						# so we need to convert the variable ID passed in brightnessVariable to an integer.
						brightnessVariable = int(brightnessVariable)
						try:
							brightness = int(indigo.variables[brightnessVariable].value)
						except ValueError:
							self.doErrorLog("Brightness value \"{}\" specified in variable \"{}\" for device \"{}\" is invalid.".format(indigo.variables[brightnessVariable].value, indigo.variables[brightnessVariable].name , device.name))
							return
						except IndexError:
							self.doErrorLog("The brightness source variable (ID{}) does not exist in the Indigo database.".format(brightnessVariable))
							return

						# Make sure the brightness specified in the variable is sane.
						if brightness < 0 or brightness > 100:
							self.doErrorLog("Brightness value \"{}\" specified in variable \"{}\" is outside the acceptable range of 0 to 100.".format(brightness, indigo.variables[brightnessVariable].name))
							return
					else:
						brightness = device.states['brightnessLevel']
				elif brightnessSource == "dimmer":
					if brightnessDevice:
						# Action properties are passed as strings. Variable and device IDs are integers
						# so we need to convert the device ID passed in brightnessDevice to an integer.
						brightnessDevice = int(brightnessDevice)
						try:
							brightness = int(indigo.devices[brightnessDevice].states['brightnessLevel'])
						except ValueError:
							self.doErrorLog("The brightness \"{}\" of the selected source device \"{}\" is invalid.".format(indigo.devices[brightnessDevice].states['brightnessLevel'], indigo.devices[brightnessDevice].name ))
							return
						except IndexError:
							self.doErrorLog("The brightness source device (ID:{}) does not exist in the Indigo database.".format(brightnessDevice))
							return
					else:
						brightness = device.states['brightnessLevel']

				# Scale the brightness value for use with Hue.
				brightness = int(round(brightness * 255.0 / 100.0))

			if not useRateVariable:
				# Not using variable, so they've specified a ramp rate.
				if rampRate == "" or rampRate == -1:
					# No ramp rate was specified. Use the device's default rate, or 0.5.
					rampRate = device.pluginProps.get('rate', 0.5)
					# Devices can have an empty string for the default ramp rate.
					#   Catch this and use a default rate of 0.5 seconds if empty.
					if rampRate == "":
						rampRate = 0.5

				try:
					rampRate = float(rampRate)
					if rampRate < 0 or rampRate > 540:
						self.doErrorLog("Ramp rate value {}\" is outside the acceptable range of 0 to 540.".format(rampRate))
						return
				except ValueError:
					self.doErrorLog("Ramp rate value \"{}\" is an invalid value. Ramp rate values can only contain numbers.".format(rampRate))
					return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Rate: {}".format(rampRate))

			else:
				# We're using a ramp rate variable.
				if not rateVarId:
					# No ramp rate variable was specified.
					self.doErrorLog("No variable containing the ramp rate time was specified.")
					return
				else:
					# A ramp rate variable was specified.
					try:
						rateVar = indigo.variables[int(rateVarId)]
						rampRate = rateVar.value
						rampRate = float(rampRate)
						if rampRate < 0 or rampRate > 540:
							self.doErrorLog("Ramp rate value \"{}\" found in variable \"{}\" is outside the acceptable range of 0 to 540.".format(rampRate, rateVar.name ))
							return
					except ValueError:
						self.doErrorLog("Ramp rate value \"{}\" found in variable \"{}\" is an invalid value. Ramp rate values can only contain numbers.".format(rampRate, rateVar.name ))
						return
					except IndexError:
						self.doErrorLog("The specified variable (ID:{}) does not exist in the Indigo database.".format(rateVarId))
						return
				if self.decideMyLog("Init"): self.indiLOG.log(10,"Rate: {}".format(rampRate))

			# Configure presets
			if preset == "concentrate":
				brightness = 219
				temperature = 4292
			elif preset == "relax":
				brightness = 144
				temperature = 2132
			elif preset == "energize":
				brightness = 203
				temperature = 6410
			elif preset == "reading":
				brightness = 240
				temperature = 2890

			# Send the command.
			self.doColorTemperature(device, temperature, brightness, rampRate)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# Set Single Alert Action
	########################################
	def alertOnce(self, action, device):
		"""
		Send a single short alert blink command to the device by calling doAlert with "select".

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"alertOnce: device:\"{}\", action:\n{}".format(device.name, action))
		try:
			# Act based on device type.
			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  
			
			if theType == 'hueAttributeController' or theType in kMotionSensorTypeIDs or theType in kTemperatureSensorTypeIDs or theType in kLightSensorTypeIDs or theType in kSwitchTypeIDs:
				# Attribute controllers and sensor devices don't support alert actions. Print the error in the Indigo log.
				self.doErrorLog("The \"{}\" device does not support Alert actions. Select a different Hue device.".format(device.name))
				return

			self.doAlert(device, "select")
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

	# Set Long Alert Action
	########################################
	def blinkActionV2(self, action, menuItem=""):
		"""
		Action callback for V2 blink that delegates to blinkV2 with action props.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    menuItem (str, default ""): the menuItem value

		Returns:
		    None
		"""
		return self.blinkV2(action.props)
		
		
	# Set Long Alert Action
	########################################
	def blinkV2(self, valuesDict, menuId=""):
		"""
		Send a breathe or signal blink command to a device via V2 API.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    menuId (str, default ""): the menu item identifier string

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"blinkV2: action:\n{}".format(valuesDict))
		try:

			devId = int(valuesDict.get("devId",-1))
			device = self.deviceCopiesFromIndigo[devId]
			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			blinkType = valuesDict.get("blinkType","")
			
			if blinkType in ['breathe']:
				requestData = { 'alert':{'action':'breathe'}}
				self.prepHpptCallV2(hubNumber, device, requestData )
				
			elif blinkType in ['signal']:
				duration = int(valuesDict.get("duration",1000))
				signal = valuesDict.get("signal","on_off")
				requestData = { 'signaling':{'signal':signal, 'duration':duration }}
				self.prepHpptCallV2(hubNumber, device, requestData )
			else:
				self.indiLOG.log(20,"blinkV2: wrong blinkType:{}".format(blinkType))
			
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return valuesDict

	# Stop Alert Action
	########################################
	def stopAlert(self, action, device):
		"""
		Send a stop alert command to the Hue bridge by calling doAlert with "none".

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"stopAlert: device:\"{}\", action:\n{}".format(device.name, action))
		try:
			# Act based on device type.
			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  
			
			if theType == 'hueAttributeController' or theType in kMotionSensorTypeIDs or theType in kTemperatureSensorTypeIDs or theType in kLightSensorTypeIDs or theType in kSwitchTypeIDs:
				# Attribute controllers and sensor devices don't support alert actions. Print the error in the Indigo log.
				self.doErrorLog("The \"{}\" device does not support Alert actions. Select a different Hue device.".format(device.name))
				return

			self.doAlert(device, "none")
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)




	# Set Effect Action
	########################################
	def effectactionV2(self, action, device):
		"""
		Action callback for V2 effect that delegates to effectV2 with action props.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		self.effectV2(action.props, device)

	# Set Effect menu
	########################################
	def effectV2(self, valuesDict, menuId):
		"""
		Send a light effect command to a device or scene via V2 API.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    menuId (str): the menu item identifier string

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"effectV2:  action:\n{}".format( valuesDict))
		try:
			# Act based on device type.
			# Act based on device type.

			doPrint = valuesDict.get('debug', False)
			effect = valuesDict.get('effect', "")
			if effect == "manual":
				effect = valuesDict.get('effectManual',"")

			if len(effect) < 4:
				self.doErrorLog("No effect specified.")
				return

			if valuesDict.get("destinationType",-1) == "light":
				devId = int(valuesDict.get("devId",-1))
				device = self.deviceCopiesFromIndigo[devId]
				hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
				requestData = { 'effects_v2':{'effect':effect}}
				self.prepHpptCallV2(hubNumber, device, requestData, doPrint=doPrint )
			else:
				hubNumber, sceneId = valuesDict.get("sceneId","").split('/')
				requestData = { 'effects_v2':{'effect':effect}}
				endpoint = "resource/scene/"+sceneId
				self.doApiV2httpCall( hubNumber, endpoint, commandType="put", device="", requestData=json.dumps(requestData), doPrint=doPrint)

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return



	# Set Effect Action
	########################################
	def effect(self, action, device):
		"""
		Validate the effect parameter from action props and send it to the device via doEffect.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"effect: device:\"{}\", action:\n{}".format(device.name, action))
		try:
			# Act based on device type.
			# Act based on device type.
			theId, theType = self.getDeviceIdAndType(device)
			if theId is None: return  
			
			if theType == 'hueAttributeController' or theType in kMotionSensorTypeIDs or theType in kTemperatureSensorTypeIDs or theType in kLightSensorTypeIDs or theType in kSwitchTypeIDs:
				# Attribute controllers and sensor devices don't support alert actions. Print the error in the Indigo log.
				self.doErrorLog("The \"{}\" device does not support Alert actions. Select a different Hue device.".format(device.name))
				return

			effect = action.props.get('effect', "")
			if effect == "manual":
				effect = action.props.get('effectManual',"")

			if len(effect) < 4:
				self.doErrorLog("No effect specified.")
				return

			else:
				self.doEffect(device, effect)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return

	# Save Preset Action
	########################################
	def savePreset(self, action, device):
		"""
		Save the current device states and optional ramp rate to a named preset in plugin preferences.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		if self.decideMyLog("EditSetup"): self.indiLOG.log(10,"Starting savePreset. action values:\n{}\nDevice/Type ID:\n{}".format(action, device) + "\n")
		errorsDict = indigo.Dict()
		errorsDict['showAlertText'] = ""
		actionType = "action"

		try:
			# Work with both Menu and Action actions.
			try:
				device = indigo.devices[int(action.get('deviceId', 0))]
				actionType = "menu"
			except AttributeError:
				# This is an action, not a menu call.
				pass

			# Check if the target is a light or group.
			if device.deviceTypeId in kGroupDeviceTypeIDs:
				bulbId = device.pluginProps.get('groupId', "")
			elif device.deviceTypeId in kLightDeviceTypeIDs:
				bulbId = device.pluginProps.get('bulbId', "")
			else:
				bulbId = ""

			# Sanity check on bulb ID
			if bulbId == "":
				self.doErrorLog("No compatible Hue device selected for \"{}\". Check settings and select a Hue light or group to control.".format(device.name))
				return (False, action, errorsDict)

			# Get the presetId.
			if actionType == "menu":
				presetId = action.get('presetId', False)
			else:
				presetId = action.props.get('presetId', False)

			if not presetId:
				self.doErrorLog("No Preset specified.")
				return (False, action, errorsDict)
			else:
				# Convert to integer.
				presetId = int(presetId)
				# Subtract 1 because key values are 0-based.
				presetId -= 1

			# Get the Ramp Rate.
			if actionType == "menu":
				rampRate = action.get('rate', "")
				# Validate Ramp Rate.
				if len(rampRate) > 0:
					try:
						rampRate = float(rampRate)
						if (rampRate < 0) or (rampRate > 540):
							errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
							errorsDict['showAlertText'] += errorsDict['rate']
							return (False, action, errorsDict)
					except ValueError:
						errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
						errorsDict['showAlertText'] += errorsDict['rate']
						return (False, action, errorsDict)
					except Exception as e:
						errorsDict['rate'] = "Invalid Ramp Rate value: {}  @line#:{})".format(e,sys.exc_info()[2].tb_lineno)
						errorsDict['showAlertText'] += errorsDict['rate']
						return (False, action, errorsDict)
			else:
				rampRate = action.props.get('rate', "")

			# If there was no Ramp Rate specified, use -1.
			if rampRate == "":
				rampRate = -1

			# Get the plugin prefs and populate them into a local array.
			presets = list()
			for num in range(0,len(self.pluginPrefs['presets'])):
				tempPresetName = self.pluginPrefs['presets'][num][0]
				tempPresetData = self.pluginPrefs['presets'][num][1]
				try:
					# Prior to version 1.2.4, the Ramp Rate index did not exist.
					tempPresetRate = self.pluginPrefs['presets'][num][2]
				except IndexError:
					tempPresetRate = -1
				presets.append(list((tempPresetName, tempPresetData, tempPresetRate)))

			# Update the new array with the submitted values.
			if actionType == "menu":
				presetName = action.get('presetName', False)
				# Return an error if the presetName is too long.
				if len(presetName) > 50:
					errorsDict['presetName'] = "The Preset Name is too long. Please choose a name that is 50 or fewer characters long."
					errorsDict['showAlertText'] += errorsDict['presetName']
					return (False, action, errorsDict)

			else:
				presetName = action.props.get('presetName', False)

			if not presetName:
				presetName = ""

			# If the submitted name is not blank, change the name in the prefs.
			if presetName != "":
				# (Index 0 = preset name).
				presets[presetId][0] = presetName
			else:
				# Submitted presetName is blank. Use the current presetName for logging.
				presetName = presets[presetId][0]

			# Create the states list dict.
			for key, value in device.states.items():
				# (Index 1 = preset data).
				presets[presetId][1][key] = value

			# Add the Ramp Rate to the Preset.
			if rampRate != -1:	# May still be a string if passed by embedded script call.
				try:
					rampRate = float(rampRate)
					if (rampRate < 0) or (rampRate > 540):
						self.doErrorLog("Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds. Value \"{}\" ignored.".format(rampRate))
						rampRate = -1
				except ValueError:
					self.doErrorLog("Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds. Value \"{}\" ignored.".format(rampRate))
					rampRate = -1
				except Exception:
					self.indiLOG.log(40,"Invalid Ramp Rate value \"{}\"".format(rampRate), exc_info=True)
					rampRate = -1
			else:
				# No Ramp Rate submitted. Use -1 to indicate this.
				rampRate = -1
			# (Index 2 = ramp rate).
			presets[presetId][2] = rampRate

			# Save the device's states to the preset.
			self.pluginPrefs['presets'] = presets

			# Log the action.
			if rampRate == -1:
				self.indiLOG.log(20,"\"{}\" states saved to Preset {} ({}".format(device.name , presetId + 1, presetName))
			else:
				self.indiLOG.log(20,"\"{}\" states saved to Preset {} ({}) with ramp rate {} sec.".format(device.name , presetId + 1, presetName, rampRate))

			# Return a tuple if this is a menu item action.
			if actionType == "menu":
				return (True, action)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return (False, action, errorsDict)


	# Recall Preset Action
	########################################
	def recallPreset(self, action0, device):
		"""
		Restore a device to the color, brightness, and mode states saved in a specified preset.

		Args:
		    action0 (indigo.actionGroup): the outer action wrapper object
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		testdebug = False
		if testdebug or self.decideMyLog("EditSetup"): self.indiLOG.log(10,"Starting recallPreset. action values:\n{}\n\n\nDevice/Type ID:>>{}<<\n".format(action0, device))
		errorsDict = indigo.Dict()
		errorsDict['showAlertText'] = ""
		actionType = "action"
		# Work with both Menu and Action actions.

		try:
			if str(action0.get('deviceId', 0)) == "0":
				errorsDict['showAlertText'] = '"all" devices currently not supported'
				self.indiLOG.log(30,"recallPreset,\"all\" devices currently not supported: \n{}".format(str(action0)))
				return (False, action0, errorsDict)
			device = indigo.devices[int(action0.get('deviceId', 0))]
			actionType = "menu"
			action = action0

		except AttributeError:
			action = action0.props
			# This is an action, not a menu call.

		# Check if the target is a light or group.
		if device.deviceTypeId in kGroupDeviceTypeIDs:
			bulbId = device.pluginProps.get('groupId', "")
		elif device.deviceTypeId in kLightDeviceTypeIDs:
			bulbId = device.pluginProps.get('bulbId', "")
		else:
			bulbId = ""

		# Sanity check on bulb ID
		if bulbId == "":
			self.doErrorLog("No compatible Hue device selected for \"{}\". Check settings and select a Hue light or group to control.".format(device.name))
			errorsDict['showAlertText'] = "error, see log"
			return (False, action, errorsDict)

		# Get the presetId.
		presetId = action.get('presetId', False)

		if not presetId:
			self.doErrorLog("No Preset specified.")
			errorsDict['showAlertText'] = "error, see log"
			return (False, action, errorsDict)
		else:
			# Convert to integer.
			presetId = int(presetId)
			# Subtract 1 because key values are 0-based.
			presetId -= 1

		# Get the Ramp Rate.
		rampRate = action.get('rate', "")
		if actionType == "menu":
			# Validate Ramp Rate.
			if len(rampRate) > 0:
				try:
					rampRate = float(rampRate)
					# Round the number to the nearest 10th.
					rampRate = round(rampRate, 1)
					if (rampRate < 0) or (rampRate > 540):
						errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
						errorsDict['showAlertText'] += errorsDict['rate']
						return (False, action, errorsDict)
				except ValueError:
					errorsDict['rate'] = "Ramp Rate must be a number between 0 and 540 seconds and can be in increments of 0.1 seconds."
					errorsDict['showAlertText'] += errorsDict['rate']
					return (False, action, errorsDict)
				except Exception as e:
					errorsDict['rate'] = "Invalid Ramp Rate value: {}  @line#:{}".format(e,sys.exc_info()[2].tb_lineno)
					errorsDict['showAlertText'] += errorsDict['rate']
					return (False, action, errorsDict)

		# If there is no Ramp Rate specified, use -1.
		if rampRate == "":
			rampRate = -1

		htype = device.pluginProps.get('type', False)
		if device.deviceTypeId in kLightDeviceTypeIDs:
			# Get the modelId from the device.
			if not htype:
				self.doErrorLog("The \"{}\" device is not a Hue device. Please select a Hue device for this action.".format(device.name))
				errorsDict['showAlertText'] = "error, see log"
				return (False, action, errorsDict)

			elif htype not in kCompatibleDeviceIDType:
				self.doErrorLog("The \"{}\" device is not a compatible Hue device. Please select a compatible Hue device.".format(device.name))
				errorsDict['showAlertText'] = "error, see log"
				return (False, action, errorsDict)

		elif device.deviceTypeId not in kLightDeviceTypeIDs and device.deviceTypeId not in kGroupDeviceTypeIDs:
			self.doErrorLog("The \"{}\" device is not a compatible Hue device. Please select a compatible Hue device.".format(device.name))
			errorsDict['showAlertText'] = "error, see log"
			return (False, action, errorsDict)

		# Sanity check on preset ID.
		try:
			preset = self.pluginPrefs['presets'][presetId]
		except Exception:
			self.indiLOG.log(40,"Preset number {} couldn't be recalled.".format( presetId + 1), exc_info=True)
			errorsDict['showAlertText'] = "error, see log"
			return (False, action, errorsDict)

		# Get the data from the preset in the plugin prefs.
		presetName = preset[0]
		presetData = preset[1]
		try:
			# Prior to version 1.2.4, this key did not exist in the presets.
			presetRate = self.pluginPrefs['presets'][presetId][2]
			# Round the saved preset ramp rate to the nearest 10th.
			presetRate = round(presetRate, 1)
		except Exception:
			# Key probably doesn't exist. Proceed as if no rate was saved.
			presetRate = -1
			pass

		# If there was no Ramp Rate override specified in the recall action,
		#   use the one saved in the Preset (if any).
		if rampRate == -1:
			rampRate = presetRate

		# If the presetData has no data, return an error as this Preset is empty.
		if len(presetData) < 1:
			# Return an error if the Preset is empty (since there's nothing to display).
			if actionType == "menu":
				errorsDict['presetId'] = "This Preset is empty. Please select a Preset that contains data (the number will have an asterisk (*) next to it)."
				errorsDict['showAlertText'] += errorsDict['presetId']
				return (False, action, errorsDict)
			else:
				self.doErrorLog("Preset  ({}) is empty. The \"{}\" device was not changed.".format(presetId + 1, device.name))
				return (False, action, errorsDict)

		# Get the brightness level (which is common to all devices).
		brightnessLevel = presetData.get('brightnessLevel', 100)
		# Convert the brightnessLevel to 0-255 range for use in the light
		#   changing method calls.
		brightness = int(round(brightnessLevel * 255.0 / 100.0))

		if testdebug: self.indiLOG.log(20,"\"{}\"  (general) set to brightness {}  at {} ramprate".format(device.name, brightness, rampRate) )

		# Act based on the capabilities of the target device.
		if device.supportsColor:
			if device.supportsWhiteTemperature and device.supportsRGB:
				# This device supports both color temperature and full color.
				colorMode = presetData.get('colorMode', "ct")
				if testdebug: self.indiLOG.log(20,"\"{}\"  (colormode:{}) set to brightness {}  at {} ramprate".format(device.name, colorMode, brightness, rampRate) )

				if colorMode == "ct":
					# Get the color temperature state (use 2800 as default).
					colorTemp = presetData.get('colorTemp', 2800)

					# Make the change to the light.
					self.doColorTemperature(device, colorTemp, brightness, rampRate)

				elif colorMode == "hs":
					# Get the hue (use 0 as the default).
					hue = presetData.get('hue', 0)
					# Convert the hue from 0-360 range to 0-65535 range.
					hue = int(round(hue * 182.0))
					# Get the saturation (use 100 as the default).
					saturation = presetData.get('saturation', 100)
					# Convert from 0-100 range to 0-255 range.
					saturation = int(round(saturation * 255.0 / 100.0))

					# Make the light change.
					self.doHSB(device, hue, saturation, brightness, rampRate)

				elif colorMode == "xy":
					# Get the x and y values (using 0.35 as default for both).
					colorX = presetData.get('colorX', 0.35)
					colorY = presetData.get('colorY', 0.35)

					# Make the light change.
					self.doXYY(device, colorX, colorY, brightness, rampRate)

			elif device.supportsWhiteTemperature and not device.supportsRGB:
				# This device only supports color temperature.
				colorMode = presetData.get('colorMode', "ct")

				if colorMode == "ct":
					# Get the color temperature state (use 2800 as default).
					colorTemp = presetData.get('colorTemp', 2800)

					# Make the change to the light.
					self.doColorTemperature(device, colorTemp, brightness, rampRate)

			elif device.supportsRGB and not device.supportsWhiteTemperature:
				# This device only supports full color and not color temperature.
				colorMode = presetData.get('colorMode', "hs")

				if colorMode == "ct":
					# The target device doesn't support color temperature.
					#   Use an alternate color rendering method such as xy.
					colorMode = "xy"

				if colorMode == "hs":
					# Get the hue (use 0 as the default).
					hue = presetData.get('hue', 0)
					# Convert the hue from 0-360 range to 0-65535 range.
					hue = int(round(hue * 182.0))
					# Get the saturation (use 100 as the default).
					saturation = presetData.get('saturation', 100)
					# Convert from 0-100 range to 0-255 range.
					saturation = int(round(saturation * 255.0 / 100.0))

					# Make the light change.
					self.doHSB(device, hue, saturation, brightness, rampRate)

				elif colorMode == "xy":
					# Get the x and y values (using 0.35 as default for both).
					colorX = presetData.get('colorX', 0.35)
					colorY = presetData.get('colorY', 0.35)

					# Make the light change.
					self.doXYY(device, colorX, colorY, brightness, rampRate)

		else:
			if testdebug: self.indiLOG.log(20,"\"{}\"  (else) set to brightness {}  at {} ramprate".format(device.name, brightness, rampRate) )
			# This device doesn't support color.  Just set the brightness.
			self.doBrightness(device, brightness, rampRate)

		# Log the action.
		if rampRate == -1:
			self.indiLOG.log(20,"\"{}\" compatible states set to Preset {} ({})".format(device.name, presetId + 1, presetName) )
		else:
			self.indiLOG.log(20,"\"{}\" compatible states set to Preset {} ({}) at ramp rate {} sec.".format(device.name, presetId + 1, presetName, rampRate) )

		# Return a tuple if this is a menu item action.
		if actionType == "menu":
			return (True, action)
		return (True, action0)


	# active  Hue Scene
	########################################
	def activateSceneAction(self, action):
		"""
		Action callback that extracts action props and delegates to activateScene.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters

		Returns:
		    None
		"""
		actionDict = action.props
		return self.activateScene(actionDict, None)


	# active  Hue Scene
	########################################
	def activateScene(self, actionDict, device):
		"""
		Activate a Hue scene via V2 or V1 API based on the bridge's configured API version.

		Args:
		    actionDict (dict): the action parameters dictionary
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		try:
			hubNumber = actionDict.get("hubNumber","0")
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting activateScene. action values:{}".format(actionDict))
			ipAddress = self.ipAddresses[hubNumber]
			if ipAddress is None:
				self.doErrorLog("No IP address set for the Hue bridge. You can get this information from the My Settings page at http://www.meethue.com")
				return

			# Make sure a scene ID was sent.
			sceneId = actionDict.get("sceneId","")
			if sceneId == "":
				self.doErrorLog("No scene selected. Check settings for this action and select a scene to recall.")
				return

			if self.apiVersion[hubNumber] == "2":
				# Create the JSON object and send the command to the bridge.
				requestData = '{"recall": {"action": "active"}}'
				# Create the command.
				command = self.httpS[self.hubVersion[hubNumber]]+"://"+self.ipAddresses[hubNumber]+"/clip/v2/resource/scene/"+sceneId
				headers = { "hue-application-key": self.hostIds[hubNumber]}

				if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Sending URL request: {}, headers:{}".format(command, headers) )

				try:
					self.setBridgeBusy(hubNumber, command,calledFrom="activateScene")
					r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout, headers=headers)
					self.resetBridgeBusy(hubNumber, command, len(r.content))

				except requests.exceptions.Timeout:
					self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(29)".format(ipAddress, kTimeout))
					self.resetBridgeBusy(hubNumber, "", 0)
					return

				except requests.exceptions.ConnectionError:
					self._createBridgeSession(hubNumber, force=True)   # drop stale connection
					self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
					self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(30)".format(ipAddress))
					self.resetBridgeBusy(hubNumber, "", 0)
					return

				if self.decideMyLog("ReadFromBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Got response - {}".format(r.content) )

			else:
				services = self.allV1Data[hubNumber]
				if "scenes" not in services: return
				scene = services['scenes'][sceneId]
				groupId  = scene['group']
				if "groups" in services:
					requestData = json.dumps({"scene": sceneId})
					# Create the command.
					command = self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}/groups/{}/action".format(ipAddress, self.hostIds[hubNumber], groupId)

					if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Sending URL request: {}".format(command) )

					try:
						self.setBridgeBusy(hubNumber, command,calledFrom="activateScene")
						r = self._getBridgeSession(hubNumber).put(command, data=requestData, timeout=kTimeout)
						self.resetBridgeBusy(hubNumber, command, len(r.content))

					except requests.exceptions.Timeout:
						self.doErrorLog("Failed to connect to the Hue bridge at {} after {} seconds. - Check that the bridge is connected and turned on.(29)".format(ipAddress, kTimeout))
						self.resetBridgeBusy(hubNumber, "", 0)
						return

					except requests.exceptions.ConnectionError:
						self._createBridgeSession(hubNumber, force=True)   # drop stale connection
						self.doErrorLog("bridge {}: connection lost, session reset".format(hubNumber), level=30)
						self.doErrorLog("Failed to connect to the Hue bridge at {}. - Check that the bridge is connected and turned on.(30)".format(ipAddress))
						self.resetBridgeBusy(hubNumber, "", 0)
						return

					if self.decideMyLog("ReadFromBridge"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Got response - {}".format(r.content) )



		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

		except: pass
		return

	# exe scene V2 
	########################################
	def recallSceneActionV2(self, action, menuId="", device=""):
		"""
		Action callback that delegates to recallSceneV2 with action props.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    menuId (str, default ""): the menu item identifier string
		    device (str, default ""): the Indigo device object being acted upon

		Returns:
		    None
		"""
		self.recallSceneV2(action.props)
		return 

	# recallSceneV2
	########################################
	def recallSceneV2(self, valuesDict, menuId=""):
		"""
		Activate a V2 API scene with optional brightness and duration parameters via HTTP PUT.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    menuId (str, default ""): the menu item identifier string

		Returns:
		    None
		"""
		try:	
			hub_sceneId = valuesDict['sceneId']
			if hub_sceneId not in self.scenesV2:
				self.indiLOG.log(30," hub/sceneId :{} is not in data ".format(hub_sceneId))
				return valuesDict
				
			hubNumber, sceneId = hub_sceneId.split("/")
				
			requestData = { 'recall': {'action':'active'} }

			if "brightness" in valuesDict:
				brightness = int(valuesDict['brightness'])
				if brightness > 0:
					requestData['recall']['dimming'] = {"brightness": int(valuesDict['brightness'])}
				
			if "duration" in valuesDict:
				duration = int(valuesDict['duration'])
				if duration > 0:
					requestData['recall']['duration'] =  int(valuesDict['duration'])

			if "speed" in valuesDict:
				speed = float(valuesDict['speed'])
				if speed >= 0.0:
					requestData['recall']['speed'] = round(speed, 2)

			endpoint = "resource/scene/"+sceneId
			
			self.doApiV2httpCall( hubNumber, endpoint, device= "", commandType="put", requestData=json.dumps(requestData))
	

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)

		return valuesDict


	# Power-On Behaviour Action (V2)
	########################################
	def powerOnBehaviourActionV2(self, action, device):
		"""
		Action callback for power-on behaviour that delegates to powerOnBehaviourV2 with action props.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		self.powerOnBehaviourV2(action.props)

	# powerOnBehaviourV2
	########################################
	def powerOnBehaviourV2(self, valuesDict, menuId=""):
		"""
		Configure what a light does when it is physically power-cycled (wall switch off/on).

		Sends a PUT to resource/light/{id} with a power_up payload using the V2 API.
		Supports presets: last_on_state, safety, powerfail, custom.
		Custom allows specifying on-mode, brightness, and color temperature.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    menuId (str, default ""): the menu item identifier string

		Returns:
		    indigo.Dict: the valuesDict unchanged
		"""
		try:
			devId = int(valuesDict.get('devId', -1))
			device = self.deviceCopiesFromIndigo.get(devId)
			if device is None:
				self.doErrorLog("powerOnBehaviourV2: no device selected")
				return valuesDict

			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			preset = valuesDict.get('preset', 'last_on_state')

			power_up = {"preset": preset, "configured": True}

			if preset == "custom":
				onMode = valuesDict.get('customOnMode', 'on')
				power_up['on'] = {"mode": onMode}

				brightMode = valuesDict.get('customBrightMode', 'previous')
				if brightMode == 'dimming':
					try:
						brightness = max(1.0, min(100.0, float(valuesDict.get('customBrightness', 80))))
					except (ValueError, TypeError):
						brightness = 80.0
					power_up['dimming'] = {"mode": "dimming", "dimming": {"brightness": brightness}}
				else:
					power_up['dimming'] = {"mode": "previous"}

				colorMode = valuesDict.get('customColorMode', 'previous')
				if colorMode == 'color_temperature':
					try:
						mirek = max(153, min(500, int(valuesDict.get('customMirek', 366))))
					except (ValueError, TypeError):
						mirek = 366
					power_up['color'] = {"mode": "color_temperature", "color_temperature": {"mirek": mirek}}
				else:
					power_up['color'] = {"mode": "previous"}

			requestData = {"power_up": power_up}
			self.prepHpptCallV2(hubNumber, device, requestData)

			if self.decideMyLog("SendCommandsToBridge"):
				self.indiLOG.log(self.sendDeviceUpdatesTo, "powerOnBehaviourV2: device:{}, preset:{}, data:{}".format(device.name, preset, requestData))

		except Exception:
			self.indiLOG.log(40, "", exc_info=True)
		return valuesDict

	# Sunrise Timed Effect Action (V2)
	########################################
	def sunriseTimedActionV2(self, action, device):
		"""
		Action callback for sunrise timed effect that delegates to sunriseTimedV2 with action props.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		self.sunriseTimedV2(action.props)

	# sunriseTimedV2
	########################################
	def sunriseTimedV2(self, valuesDict, menuId=""):
		"""
		Start or stop a sunrise timed effect on a light via the V2 API.

		Sends a PUT to resource/light/{id} with a timed_effects payload.
		The bridge manages the sunrise transition autonomously for the given duration.
		Only supported on newer Hue bulbs with timed_effects capability.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    menuId (str, default ""): the menu item identifier string

		Returns:
		    indigo.Dict: the valuesDict unchanged
		"""
		try:
			devId = int(valuesDict.get('devId', -1))
			device = self.deviceCopiesFromIndigo.get(devId)
			if device is None:
				self.doErrorLog("sunriseTimedV2: no device selected")
				return valuesDict

			hubNumber, ipAddress, hostId, paired = self.getIdsFromDevice(device)
			action = valuesDict.get('action', 'start')

			if action == 'stop':
				requestData = {"timed_effects": {"effect": "no_effect"}}
			else:
				try:
					duration = int(valuesDict.get('duration', 900000))
				except (ValueError, TypeError):
					duration = 900000
				requestData = {"timed_effects": {"effect": "sunrise", "duration": duration}}

			self.prepHpptCallV2(hubNumber, device, requestData)

			if self.decideMyLog("SendCommandsToBridge"):
				self.indiLOG.log(self.sendDeviceUpdatesTo, "sunriseTimedV2: device:{}, action:{}, data:{}".format(device.name, action, requestData))

		except Exception:
			self.indiLOG.log(40, "", exc_info=True)
		return valuesDict

	# Recall Smart Scene Action (V2)
	########################################
	def recallSmartSceneActionV2(self, action, device):
		"""
		Action callback for smart scene recall that delegates to recallSmartSceneV2 with action props.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		self.recallSmartSceneV2(action.props)

	# recallSmartSceneV2
	########################################
	def recallSmartSceneV2(self, valuesDict, menuId=""):
		"""
		Activate or deactivate a V2 smart scene via HTTP PUT.

		Smart scenes adapt their color temperature and brightness to the natural light cycle
		and time of day. They are activated per room or zone and manage themselves autonomously.

		Sends PUT resource/smart_scene/{uuid} with {"recall": {"action": "activate"}} or "deactivate".

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    menuId (str, default ""): the menu item identifier string

		Returns:
		    indigo.Dict: the valuesDict unchanged
		"""
		try:
			hub_sceneId = valuesDict.get('sceneId', "")
			if not hub_sceneId or "/" not in hub_sceneId:
				self.doErrorLog("recallSmartSceneV2: no smart scene selected")
				return valuesDict

			hubNumber, sceneUuid = hub_sceneId.split("/", 1)
			action = valuesDict.get('action', 'activate')
			requestData = json.dumps({"recall": {"action": action}})
			endpoint = "resource/smart_scene/" + sceneUuid

			self.doApiV2httpCall(hubNumber, endpoint, device="", commandType="put", requestData=requestData)

			if self.decideMyLog("SendCommandsToBridge"):
				self.indiLOG.log(self.sendDeviceUpdatesTo, "recallSmartSceneV2: hub:{}, scene:{}, action:{}".format(hubNumber, sceneUuid, action))

		except Exception:
			self.indiLOG.log(40, "", exc_info=True)
		return valuesDict

	# Recall Hue Scene Action
	########################################
	def recallScene(self, action, device):
		"""
		Recall a Hue scene by extracting sceneId and groupId and calling doScene.

		Args:
		    action (indigo.actionGroup): the Indigo action object containing action parameters
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    None
		"""
		errorsDict = indigo.Dict()
		errorsDict['showAlertText'] = ""
		# Work with both Menu and Action actions.
		try:
			actionDict = action.props
			# If this succeeds, no need to do anything.
		except AttributeError:
			# If there is an attribute error, this is a Plugins menu call.
			actionDict = action
		if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting recallScene. action values:\n{}\nDevice/Type ID:\n{}\n".format(actionDict, device))

		# Get the sceneId.
		sceneId = actionDict.get('sceneId', False)
		hubNumber = actionDict.get('hubNumber', "0")

		if not sceneId:
			self.doErrorLog("No Scene specified.")
			return (False, action)

		# Get the groupId.
		groupId = actionDict.get('groupId', False)

		if not groupId:
			# No group ID specified.  Assume it should be "0" (apply scene to all devices).
			# doScene compares against the string "0" and the groups dict is keyed by strings.
			groupId = "0"

		# Recall the scene.
		self.doScene(groupId, sceneId, hubNumber)

		return (True, action)


	# print to logfile info from hub
	########################################
  # Bulb List Generator

	# printsListGenerator
	########################################
	def printsListGenerator(self, filter="", valuesDict=None, typeId="", targetId=0):
		"""
		Generate a sorted list of Hue devices or scenes for print-to-log menu items.

		Args:
		    filter (str, default ""): optional filter string for list generation
		    valuesDict (indigo.Dict, default None): UI values dictionary from the dialog or action config
		    typeId (str, default ""): the device or action type identifier string
		    targetId (int, default 0): the target Indigo device ID for list callbacks

		Returns:
		    list: list of (value, label) tuples for UI population
		"""
		# Used in actions that need a list of Hue bridge devices.
		#if self.decideMyLog("EditSetup"): self.indiLOG.log(20,"Starting printsListGenerator.\n  filter: {}\n  valuesDict: {}\n  typeId: {}\n  targetId: {}".format(filter, str(valuesDict), typeId, targetId))
		xList = list()

		for hubNumber in sorted(self.ipAddresses, key=self.ipAddresses.get):
			if filter in self.allV1Data[hubNumber]:
				for ID in self.allV1Data[hubNumber][filter]:
					xList.append([ID+"-"+hubNumber, hubNumber+"-"+ID+"-"+self.allV1Data[hubNumber][filter][ID]['name']])
		#if filter.lower().find("scene") >-1: self.indiLOG.log(20,"printsListGenerator:  xList={}".format(xList))
		return sorted(xList, key=lambda tup: tup[1])


	####----------------- initiate  findHueBridges run   ---------
	########################################
	def updateBridges(self, valuesDict):
		"""
		Initiate a new findHueBridges network scan by setting the force scan timestamp.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config

		Returns:
		    None
		"""
		# initiate  findHueBridges run
		self.findHueBridgesNowForce = time.time()
		return valuesDict


	# _firstReachableConfiguredBridge
	########################################
	def _firstReachableConfiguredBridge(self, port=443, perHostTimeout=0.6):
		"""Quick unicast test, run from inside Indigo's own process: try a TCP connect to each configured
		bridge IP. Returns the first IP that answers, else None. Used to tell a multicast-only block apart
		from a full macOS Local Network denial - a Terminal test cannot, it has its own Local Network grant."""
		for hub in list(self.ipAddresses):
			ip = self.ipAddresses.get(hub, "")
			if not self.isvalidIP(ip): continue
			s = None
			try:
				s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
				s.settimeout(perHostTimeout)
				s.connect((ip, port))
				return ip
			except Exception:
				pass
			finally:
				if s is not None:
					try:	s.close()
					except Exception:	pass
		return None

	# _canReachInternet
	########################################
	def _canReachInternet(self, hosts=(("www.google.com", 443), ("1.1.1.1", 443)), perHostTimeout=1.5):
		"""TCP-connect 'ping' to a public host, run from inside Indigo's own process. Returns True on the
		first host that answers. Pure Python (no /sbin/ping subprocess). Used to confirm a Local Network
		block: if the WAN is reachable here but the LAN is not, macOS is blocking local-network access
		specifically (that gate does not affect internet traffic). 1.1.1.1 is a raw-IP fallback so a DNS
		hiccup does not give a false 'no internet'."""
		for host, port in hosts:
			s = None
			try:
				s = socket.create_connection((host, port), timeout=perHostTimeout)
				return True
			except Exception:
				pass
			finally:
				if s is not None:
					try:	s.close()
					except Exception:	pass
		return False

	####----------------- use bonjour to find local hue bridges , store in self.bridgesAvailable, to be used in config setup  ---------
	########################################
	def _discoverHueBridgesMDNS(self, timeout=2.0):
		"""Discover Hue bridges on the LAN via multicast DNS, pure stdlib (replaces the macOS dns-sd shell
		calls). Multicast-queries PTR _hue._tcp.local. on 224.0.0.251:5353 and parses the SRV/TXT/A records
		in the replies. Returns {BRIDGEID(upper): {"ipAddress": ip, "name": host}} for every bridge that
		reported both a bridgeid (TXT) and an IPv4 (A)."""
		import struct
		MCAST = "224.0.0.251"; PORT = 5353; SERVICE = "_hue._tcp.local"

		def enc_name(name):
			out = b""
			for lab in name.split("."):
				if lab:
					lb = lab.encode("utf-8")
					out += bytes([len(lb)]) + lb
			return out + b"\x00"

		def dec_name(data, off):
			# decode a DNS name, following 0xC0 compression pointers; returns (name, offset-after-name)
			labels = []; jumped = False; nxt = off; hops = 0
			while True:
				if off >= len(data) or hops > 128: break
				ln = data[off]
				if ln == 0:
					if not jumped: nxt = off + 1
					break
				if (ln & 0xC0) == 0xC0:
					if off + 1 >= len(data): break
					ptr = ((ln & 0x3F) << 8) | data[off + 1]
					if not jumped: nxt = off + 2
					off = ptr; jumped = True; hops += 1
					continue
				off += 1
				labels.append(data[off:off + ln].decode("utf-8", "replace"))
				off += ln
			return ".".join(labels), nxt

		# one PTR question; QU (unicast-response) bit set in qclass so bridges may also reply to our port
		query = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0) + enc_name(SERVICE) + struct.pack(">HH", 12, 0x8001)

		srvHost = {}; txtBridge = {}; hostIp = {}
		sock = None
		try:
			sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
			sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
			try:	sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
			except Exception:	pass
			try:
				sock.bind(("", PORT))	# share 5353 with the OS mDNS responder, join the group to catch replies
				mreq = struct.pack("=4sl", socket.inet_aton(MCAST), socket.INADDR_ANY)
				sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
			except Exception:
				try:	sock.close()
				except Exception:	pass
				sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
				sock.bind(("", 0))	# fall back to an ephemeral port, rely on QU unicast replies
			try:	sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
			except Exception:	pass
			try:
				sock.sendto(query, (MCAST, PORT))
			except OSError as e:
				# errno 65 EHOSTUNREACH (or 51 ENETUNREACH) on a multicast send to 224.0.0.251 is the
				# signature of macOS blocking this process's local-network traffic. To tell a multicast-only
				# block apart from a full Local Network denial, probe a unicast connect to a configured bridge
				# (in this same process - a Terminal test has its own separate grant and cannot see this).
				if getattr(e, "errno", None) in (65, 51):
					# primary test: can we reach the bridge directly (LAN-specific "ping")?
					reachable = self._firstReachableConfiguredBridge()
					if reachable:
						self.doErrorLog("mDNS bridge auto-discovery is blocked (errno {} on the multicast send to 224.0.0.251), but a DIRECT connection to your configured bridge at {} works. So this is a multicast-only restriction, not a full Local Network block: existing bridges/devices keep working, only automatic discovery of NEW bridges is affected. To restore discovery, grant Indigo 'Local Network' access (System Settings > Privacy & Security > Local Network) and restart the server.".format(e.errno, reachable), level=30, key="localNetworkBlocked")
					# bridge unreachable: use the internet check to tell a LAN-specific block from a real outage
					elif self._canReachInternet():
						self.doErrorLog("Local Network access appears BLOCKED for Indigo (errno {} on the multicast send; no configured bridge is reachable directly, yet the public internet IS reachable from this same process). Internet up + LAN down = macOS is blocking local-network access specifically. Fix: System Settings > Privacy & Security > Local Network, enable Indigo (toggle off/on if already on), then restart the Indigo server. This commonly resets after an Indigo version upgrade.".format(e.errno), level=30, key="localNetworkBlocked")
					else:
						self.doErrorLog("Hue plugin cannot reach the LAN (errno {} on the multicast send, no configured bridge reachable) AND cannot reach the public internet either. This looks like a general network outage for the Indigo server (network down, VPN, DNS, or firewall), not a Local Network permission problem - check the Mac's network connection first.".format(e.errno), level=30, key="localNetworkBlocked")
					return {}
				raise

			deadline = time.time() + timeout
			while True:
				remaining = deadline - time.time()
				if remaining <= 0: break
				sock.settimeout(remaining)
				try:	pkt, _addr = sock.recvfrom(9000)
				except socket.timeout:	break
				except Exception:	continue
				try:
					if len(pkt) < 12: continue
					qd, an, ns, ar = struct.unpack(">HHHH", pkt[4:12])
					off = 12
					for _ in range(qd):
						_, off = dec_name(pkt, off); off += 4
					for _ in range(an + ns + ar):
						rname, off = dec_name(pkt, off)
						if off + 10 > len(pkt): break
						rtype, rclass, ttl, rdlen = struct.unpack(">HHIH", pkt[off:off + 10])
						off += 10; rdstart = off; off += rdlen
						if rtype == 33:						# SRV: prio(2) weight(2) port(2) target(name)
							tgt, _ = dec_name(pkt, rdstart + 6)
							srvHost[rname] = tgt
						elif rtype == 16:					# TXT: length-prefixed key=value strings
							i = rdstart; end = min(rdstart + rdlen, len(pkt))
							while i < end:
								l = pkt[i]; i += 1
								s = pkt[i:i + l].decode("utf-8", "replace"); i += l
								if s.lower().startswith("bridgeid="):
									txtBridge[rname] = s.split("=", 1)[1]
						elif rtype == 1 and rdlen == 4:		# A: IPv4 for the SRV target host
							hostIp[rname] = ".".join(str(b) for b in pkt[rdstart:rdstart + 4])
				except Exception:
					continue
		except Exception:
			self.indiLOG.log(30, "", exc_info=True)
		finally:
			if sock is not None:
				try:	sock.close()
				except Exception:	pass

		result = {}
		for inst, bid in txtBridge.items():
			host = srvHost.get(inst)
			ip = hostIp.get(host) if host else None
			if bid and ip:
				result[bid.upper()] = {"ipAddress": ip, "name": host or inst}
		return result

	def findHueBridges(self):# , startTime):
		"""
		Continuously discover local Hue bridges via multicast DNS (pure Python) and store results in bridgesAvailable.

		Args:
		    self) (any): the self) value

		Returns:
		    None
		"""
		self.indiLOG.log(20,"findHueBridges:  process starting")
		self.findHueBridgesDict['status'] = "running"
		bridgesAvailableOld = dict()
		self.bridgesAvailable = dict()
		self.timeWhenNewBridgeRunFinished = 0
		normalwaitBetweentriesFindBridges = 300
		first = True
		self.findHueBridgesAreBeingupdated = "updating"

		while True:
			if self.decideMyLog("FindHueBridge"): self.indiLOG.log(10,"findHueBridges:  next try")
			self.findHueBridgesNow = time.time() + normalwaitBetweentriesFindBridges
			lastFindBridges = time.time()
			try:
				if self.pluginState == "stop" or self.findHueBridgesDict['status'] == "stop":
					self.indiLOG.log(30,"findHueBridges: stopping process due to stop request")
					return

				self.findHueBridgesAreBeingupdated = "updating"
				# discover local Hue bridges via multicast DNS (pure Python; replaces the macOS dns-sd shell calls)
				found = self._discoverHueBridgesMDNS(timeout=2.0)
				if self.decideMyLog("FindHueBridge"): self.indiLOG.log(10,"findHueBridges: mDNS found {}".format(found))
				for bridgeId, info in found.items():
					if bridgeId not in self.bridgesAvailable:
						self.bridgesAvailable[bridgeId] = {"ipAddress": info["ipAddress"], "hubNumber": "", "linked": False}
					else:
						self.bridgesAvailable[bridgeId]["ipAddress"] = info["ipAddress"]


				## now wait for next round, using delay to update dicts
				self.timeWhenNewBridgeRunFinished = time.time()
				self.findHueBridgesAreBeingupdated = "updated"
				for ii in range(normalwaitBetweentriesFindBridges):
					if self.findHueBridgesDict['status'] == "stop": return
					if self.pluginState == "stop": return

					hubNumbers = list()
					for hubNumber in self.ipAddresses:
						if not self.hubIsEnabled[hubNumber]: continue
						if hubNumber in self.allV1Data:
							hubNumbers.append(hubNumber)
							if "config" in self.allV1Data[hubNumber]:
								if "bridgeid" in self.allV1Data[hubNumber]['config']:
									bridgeId = self.allV1Data[hubNumber]['config'].get('bridgeid',"")
									if bridgeId in self.bridgesAvailable:
										self.bridgesAvailable[bridgeId]['hubNumber'] = hubNumber
										self.bridgesAvailable[bridgeId]['linked'] = True
									else:
										pass
										# self.bridgesAvailable[bridgeId] = {"ipAddress":"","hubNumber":"", "linked": False}

					for bridgeId in self.bridgesAvailable:
						# only announce a genuinely NEW, not-yet-paired bridge; an already-linked bridge reappearing
						# in a scan (e.g. a menu-forced rescan) is not news
						if bridgeId not in bridgesAvailableOld and not self.bridgesAvailable[bridgeId].get("linked", False):
							if not first:
								self.indiLOG.log(30,"!!!! \nfindHueBridges: new (unpaired) bridge found:{}\n!!!!".format(self.bridgesAvailable[bridgeId]))
								for hubNumber in self.ipAddresses:
									if not self.hubIsEnabled[hubNumber]: continue
									self.lastTimeHTTPGet[hubNumber]['all'] = time.time() + 30

					bridgesAvailableOld = copy.copy(self.bridgesAvailable)

					first = False
					if time.time() - lastFindBridges >  normalwaitBetweentriesFindBridges:
						break
					if time.time() - self.findHueBridgesNowForce < 10:
						break

					#end of loop wait 1 secs each for shutdown commend intercept
					try:	self.sleep(1)
					except:	break
			except Exception:
				try:	self.sleep(1)
				except: pass
		return


	# print  Preset Menu Action to log
	########################################
	def displayPreset(self, valuesDict, typeId):
		"""
		Display the name, ramp rate, and state data of a selected preset in the Indigo log.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    typeId (str): the device or action type identifier string

		Returns:
		    tuple: (indigo.Dict valuesDict, indigo.Dict errorsDict)
		"""
		if self.decideMyLog("EditSetup"): self.indiLOG.log(self.sendDeviceUpdatesTo,"Starting displayPreset. action values:\n{}\nType ID:{}\n".format(valuesDict, typeId) )
		errorsDict = indigo.Dict()
		errorsDict['showAlertText'] = ""

		# Get the presetId.
		presetId = valuesDict.get('presetId', False)

		if not presetId:
			errorsDict['presetId'] = "No Preset is selected."
			errorsDict['showAlertText'] += errorsDict['presetId']
			return (False, valuesDict, errorsDict)

		else:
			# Convert to integer.
			presetId = int(presetId)
			# Subtract 1 because key values are 0-based.
			presetId -= 1

		# Get the data from the preset in the plugin prefs.
		presetName = self.pluginPrefs['presets'][presetId][0]
		presetData = self.pluginPrefs['presets'][presetId][1]
		try:
			# Prior to version 1.2.4, this key did not exist in the presets.
			presetRate = self.pluginPrefs['presets'][presetId][2]
			# Round the saved preset ramp rate to the nearest 10th.
			presetRate = round(presetRate, 1)
		except Exception:
			# Key probably doesn't exist. Proceed as if no rate was saved.
			presetRate = -1
			pass

		# Return an error if the Preset is empty (since there's nothing to display).
		if len(presetData) < 1:
			errorsDict['presetId'] = "This Preset is empty. Please select a Preset that contains data (the number will have an asterisk (*) next to it)."
			errorsDict['showAlertText'] += errorsDict['presetId']
			return (False, valuesDict, errorsDict)

		# Display the Preset data in the Indigo log.
		logRampRate = "{} sec".format(presetRate)
		if presetRate == -1:
			logRampRate = "(none specified)"
		self.indiLOG.log(20,"Displaying Preset {} ({}) stored data:\nRamp Rate: {} {}\n".format(presetId + 1, presetName, logRampRate, presetData))

		# Return a tuple to dismiss the menu item dialog.
		return (True, valuesDict)


	# print device info etc to indigolog
	########################################
	def startTrackSpecificDevice(self, valuesDict, menuItem):
		"""
		Enable detailed state-change logging for a specific Hue device by ID.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    menuItem (any): the menuItem value

		Returns:
		    None
		"""
		try:
			if self.decideMyLog("SendCommandsToBridge"): self.indiLOG.log(10,"Starting startTrackSpecificDevice with {}.".format(valuesDict))
			whatToPrint     = valuesDict.get('whatToPrint', "")
			sensorId     = valuesDict.get('sensorId', "")
			bulbId     = valuesDict.get('bulbId', "")
			if whatToPrint == "sensor": 
				deviceId = int(sensorId)
				ID = sensorId
			else:
				deviceId = int(bulbId)
				ID = bulbId
			device = self.deviceCopiesFromIndigo[deviceId]
			self.trackSpecificDevice = deviceId
			hubNumber = device.states['bridge']
			self.indiLOG.log(20,"startTrackSpecificDevice: Bridge:{}, id:{}, type:{}, bridgeName:{}, devId:{}, IndigoName:{}.".format(hubNumber, self.deviceList[deviceId]['indigoV1Number'], whatToPrint, self.allV1Data[hubNumber][whatToPrint][ID]['name'], deviceId, device.name))

		except	Exception:
			self.indiLOG.log(40,"", exc_info=True)


	# print device info etc to indigolog
	########################################
	def stopTrackSpecificDevice(self, valuesDict, menuItem):
		"""
		Disable specific device tracking by resetting trackSpecificDevice to 0.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    menuItem (any): the menuItem value

		Returns:
		    None
		"""
		self.indiLOG.log(20,"stopTrackSpecificDevice")
		self.trackSpecificDevice = 0
		return
	# print config etc
	########################################
	def printHueData(self, valuesDict, menuItem):
		"""
		Print formatted Hue bridge statistics, device mappings, and debug data to the Indigo log.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    menuItem (any): the menuItem value

		Returns:
		    None
		"""

		#self.indiLOG.log(30,"{}".format(valuesDict))
		try:
			indigoList = dict()
			sortBy = valuesDict['sortBy']
			outAll = "\n"
			deltaTime = (time.time() - self.startTimeForbytesReceived ) / 60.
			if deltaTime > 0.3:
				if valuesDict['whatToPrint'].find("bytesSend") > -1:
					outAll =  "\n"
					outAll += "\n===================================================================================================================================="
					outAll += "\n===== Number of packes and bytes send and received  in {:5.1f} minutes ======  ---------send---------        -------received ---------".format(deltaTime)
					for hubNumber in sorted(self.bytesSend):
						#self.indiLOG.log(20,f"{self.bytesSend[hubNumber]}\n\n")
						out = ""
						if "types" in self.bytesSend[hubNumber]:
							bs = self.bytesSend[hubNumber]['types']
							totpkts = 0
							totbytes = 0
							totpktsr = 0
							totbytesr = 0
							out += "\nBridge #:{:1} cmd ------------------------------------------------------       #Pkt      bytes  avSize       #Pkt        bytes  aveSize".format(hubNumber)
							for cmd in bs:
								if cmd not in ['events']:
									totpkts += bs[cmd]['send']
									totbytes += bs[cmd]['sendL']
									totpktsr += bs[cmd]['rec']
									totbytesr += bs[cmd]['recL']
									out += "\n{:70}  {:8} {:10} {:7.0f} {:10} {:12} {:8.0f}".format(cmd, bs[cmd]['send'], bs[cmd]['sendL'], bs[cmd]['sendL']/max(1,bs[cmd]['send']), bs[cmd]['rec'], bs[cmd]['recL'],  bs[cmd]['recL']/max(1,bs[cmd]['rec']) )
	
							out += "\n{:70} -------------------------------------------------------------".format(" ")
							out += "\n{:70}  {:8} {:10} {:7.0f} {:10} {:12} {:8.0f}".format("total", 				totpkts, 			totbytes, 			totbytes/max(1,totpkts),	totpktsr, 			totbytesr, 				totbytesr /max(1,totpktsr)  )
							out += "\n{:70}  {:8.1f} {:10.1f} {:7} {:10.1f} {:12.0f} {:8}".format("   ... / minute", totpkts/deltaTime,	totbytes/deltaTime,	" ", 						totpktsr/deltaTime, totbytesr/deltaTime ,	" ")
						if "events" in self.bytesSend[hubNumber]:
							bs = self.bytesSend[hubNumber]['events']
							if bs['id'] > 0:
								out += "\n"
								out += "\n{:98}  {:10} {:12} {:8.0f}".format(   "event ids . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . ", bs['id'],  bs['idL'], 	bs['idL']/max(1, bs['id'])  )
								out += "\n{:98}  /{:9.1f} {:12.0f} {:8}".format("   ... / minute",		bs['id']/deltaTime, bs['idL']/deltaTime ,  " ")
								out += "\n{:98}  {:10} {:12} {:8.0f}".format(   "events data . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . ", bs['data'],  bs['dataL'], 	bs['dataL']/max(1, bs['data'])  )
								out += "\n{:98}  /{:9.1f} {:12.0f} {:8}".format("   ... / minute",		bs['data']/deltaTime, bs['dataL']/deltaTime ,	" ")
								out += "\n{:98}  {:10} {:12} {:8.0f}".format(   "events Update . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . ", bs['upd'],  bs['updL'], 	bs['updL']/max(1, bs['upd'])  )
								out += "\n{:98}  /{:9.1f} {:12.0f} {:8}".format("   ... / minute",		bs['upd']/deltaTime, bs['updL']/deltaTime ,	" ")
								out += "\n{:98}  {:10} {:12} {:8.0f}".format(   "events other . . . . . . . . . . . . . . . . . . . . . . . . . . .. . . . . . . . . . . ", bs['other'],  bs['otherL'], 	bs['otherL']/max(1, bs['other'])  )
								out += "\n{:98}  /{:9.1f} {:12.0f} {:8}".format("   ... / minute",		bs['other']/deltaTime, bs['otherL']/deltaTime ,	" ")
						out +="\n===================================================================================================================================="

						if "eventFreq" in self.bytesSend[hubNumber]:
							bs = self.bytesSend[hubNumber]["eventFreq"]
							if bs[0] > 0:
								out += "\n"
								tot = float(max(1.,sum(bs)))
								outF = ""
								for nn in range(len(bs)):	
									xx = bs[nn] * 100. / tot
									if xx > 0 and xx < 0.01: xx = 0.01 
									outF += f"{xx:6.2f} "
									
								bs5 = self.bytesSend[hubNumber]["eventFreq5"]
								tot5 = float(max(1.,sum(bs5)))
								outF5 = ""
								for nn in range(len(bs5)):	
									xx = bs5[nn] * 100. / tot5
									if xx > 0 and xx < 0.01: xx = 0.01 
									outF5 += f"{xx:6.2f} "
									
								out += "\ntime [secs] between events received,  -- if at least one: set to max(x,0.01%) = 1 in 10,000 events"
								out += "\ntot entries           secs:    <20    <40    <60    <80   <100   <120   <140   <160   <180   >180"
								out += "\n{:10}   frequencies[%] {}".format(int(tot), outF)
								out += "\ntot entries           secs:     <4     <8    <12    <16    >16"
								out += "\n{:10}   frequencies[%] {}".format(int(tot5), outF5)
								out += "\n ==================================================================================================================================="
								out += "\n"
						outAll += out

					# rolling list of the last (up to 100) eventstream reconnects
					reconnects = list(self._reconnectLog)	# copy — listener thread may append concurrently
					outAll += "\n===================================================================================================================================="
					totRecov = sum((e.get("skipped") or 0) for e in reconnects)
					avgGap = (sum(e.get("gap",0) for e in reconnects) / len(reconnects)) if reconnects else 0
					outAll += "\n===== eventstream reconnects (last {} of 100) — {} replayed, avg gap {:.0f}s =====".format(len(reconnects), totRecov, avgGap)
					if not reconnects:
						outAll += "\n   (none since plugin start)"
					else:
						outAll += "\n   {:<19} {:>3} {:>5} {:>7}  {:<9} {:>10}".format("when", "hub", "gap", "recov'd", "last event", "next event received")
						for e in reconnects:
							sk = e.get('skipped')
							recTxt = "pending" if sk is None else str(sk)
							try:	lastEpoch = int(str(e.get('lastId')).split(':')[0])
							except Exception:	lastEpoch = 0
							lastTxt = datetime.datetime.fromtimestamp(lastEpoch).strftime("%H:%M:%S") if lastEpoch else "-"
							try:	nextTxt = "+{}s".format(int(str(e.get('firstId')).split(':')[0]) - lastEpoch)
							except Exception:	nextTxt = "-"
							outAll += "\n   {:<19} {:>3} {:>4}s {:>7}  {:<19} {:>10}".format(e.get('ts',''), str(e.get('hub','')), e.get('gap',0), recTxt, lastTxt, nextTxt)
					outAll += "\n ==================================================================================================================================="
					self.indiLOG.log(20,outAll)
						
					if valuesDict['whatToPrint'].find("Reset") > -1:
						self.startTimeForbytesReceived = time.time()
						self.bytesSend = dict()


			if valuesDict['whatToPrint'] == "indigoIdToOwnerId":
				out = "\n"
				out += "== indigo devices to hue ownerid for apiv2 only\n"
				out += "\n  device name                                id ------/ type : resource IDs  \n"
				for indigoId in self.indigoIdToService:
					if indigoId in self.deviceCopiesFromIndigo:
						out += "\n> {:40} {:12}".format(self.deviceCopiesFromIndigo[indigoId].name, indigoId)
						for devType in self.indigoIdToService[indigoId]:
							out += "\n                        {:>20}:     {}".format(devType, " ".join(self.indigoIdToService[indigoId][devType]))
				out += "\n  device name                                id ------/ type : resource IDs  \n"
				self.indiLOG.log(20,"{}\n".format(out))


			if valuesDict['whatToPrint'] == "shortBridgeInfo":
				out = "\nbridge lights groups scenes users resources Active/rules schedules Physicl/sensors ZigBC ip Numbers -- BridgeIds------- apiV <hostIds / keys / user names>"
				#self.indiLOG.log(20,"Max       /{:2}    /{:2}    /{:2}                   /{:2}       /{:2}     /{:2}     ".format(kmaxHueItems['lights'], kmaxHueItems['groups'], kmaxHueItems['scenes'], kmaxHueItems['rules'], kmaxHueItems['schedules'], kmaxHueItems['sensors'] ))
				hublist= list()
				for hubNumber in self.ipAddresses:
					hublist.append(hubNumber)

				for hubNumber in sorted(hublist):
					if hubNumber in self.allV1Data:
						activeRules = 0
						physicalSensors = 0
						if "lights" in self.allV1Data[hubNumber]:
							for ii in self.allV1Data[hubNumber]['rules']:
								if not self.allV1Data[hubNumber]['rules'][ii].get('recycle',False):
									activeRules += 1
							for ii in self.allV1Data[hubNumber]['sensors']:
								if self.allV1Data[hubNumber]['sensors'][ii].get('type','').find("CLIPGenericStatus") == -1:
									physicalSensors += 1

							xxx = "#{:5s} {:6d} {:6d} {:6d} {:5d} {:9d}  {:5d}/{:<5d} {:9d} {:7d}/{:<7d} {:5} {:13s} {:14} {:>3}  {:20s}".format(
								hubNumber,
								len(self.allV1Data[hubNumber]['lights'] ),
								len(self.allV1Data[hubNumber]['groups'] ),
								len(self.allV1Data[hubNumber]['scenes'] ),
								len(self.allV1Data[hubNumber]['users'] ),
								len(self.allV1Data[hubNumber]['resourcelinks'] ),
								activeRules,
								len(self.allV1Data[hubNumber]['rules'] ),
								len(self.allV1Data[hubNumber]['schedules'] ),
								physicalSensors,
								len(self.allV1Data[hubNumber]['sensors'] ),
								self.allV1Data[hubNumber]['config']['zigbeechannel'],
								self.ipAddresses[hubNumber],
								self.allV1Data[hubNumber]['config']['bridgeid'],
								self.apiVersion[hubNumber],
								self.hostIds[hubNumber]
							).replace("\n","")
							out += "\n" + xxx

						else:
							out += "\n#{:5s}; ipNumber:{} --- not properly setup, no data received from bridge, try to re-pair".format(hubNumber, self.ipAddresses[hubNumber])
							out += "\n        pluginPrefs IP#s: {},   ..hostIDs:   {}".format(self.pluginPrefs.get('addresses','empty'), self.pluginPrefs.get('hostIds','empty') )
							out += "\n        self.ipNumbers:   {}    self.hostIds:{}, paired:{}".format(self.ipAddresses, self.hostIds, self.paired  )

					else:
						out += "\n#{:5s}; ipNumber:{} --- bridge not setup, not paired or bridge is not connected".format(hubNumber, self.ipAddresses[hubNumber])
						out += "\n        pluginPrefs IP#s: {},   ..hostIDs:   {}".format(self.pluginPrefs.get('addresses','empty'), self.pluginPrefs.get('hostIds','empty'))
						out += "\n        self.ipNumbers:   {}    self.hostIds:{}, paired:{}".format(self.ipAddresses, self.hostIds, self.paired  )

				self.indiLOG.log(20, out)
				outIgnore = ""
				for dev in self.ignoreDevices:
					if dev.find("hub") == -1: outIgnore += dev+"; "
				if len(outIgnore) > 2:
					self.indiLOG.log(20,"Ignored Hue devices (bridge#/type/devId):::  {}".format(outIgnore))




			elif  valuesDict['whatToPrint'] == "config":
				outs = ['\n======================= print Hue Config =====================']
				for hubNumber in sorted(self.ipAddresses):
					if valuesDict['whatToPrint'] not in self.allV1Data[hubNumber]: continue
					activeRules = 0
					deletedRules = 0
					physicalSensors = 0
					for ii in self.allV1Data[hubNumber]['rules']:
						if not self.allV1Data[hubNumber]['rules'][ii].get('recycle',False):
							activeRules +=1
						if self.allV1Data[hubNumber]['rules'][ii].get('status','').find("resourcedeleted") >-1:
							deletedRules +=1
					for ii in self.allV1Data[hubNumber]['sensors']:
						if self.allV1Data[hubNumber]['sensors'][ii].get('type','').find("CLIPGenericStatus") ==-1:
							physicalSensors +=1

					theDict = self.allV1Data[hubNumber][valuesDict['whatToPrint']]
					outs.append("===== Bridge#:    {:1}                ipNumber:  {:<15}      mac:        {}".format(hubNumber, self.ipAddresses[hubNumber], theDict['mac']))
					outs.append(" zigbee channel: {:2}                swversion: {:<15}      apiversion: {}".format(theDict['zigbeechannel'], theDict['swversion'], theDict['apiversion']))
					outs.append(" bridgeid:       {:15}  modelid:   {:<15}      paired:     {}  ".format(theDict.get('bridgeid',""), theDict['modelid'], self.paired[hubNumber]))

					for xx in kmaxHueItems:
						if xx not in ['rules','sensors']:
							outs.append(" # of {:27s} {:3d}".format(xx, len(self.allV1Data[hubNumber][xx])))
					outs.append(" # of sensors(all/phys)           {:3d}/{:}".format(len(self.allV1Data[hubNumber]['sensors']), physicalSensors))
					outs.append(" # of rules(all/Active/deleted)   {:3d}/{:}/{:}  ".format(len(self.allV1Data[hubNumber]['rules']), activeRules, deletedRules))

					IDlist = self.makeSortedIDList(theDict['whitelist'], 'last use date')

					outs.append("registered users (Whitelist), go to https://account.meethue.com/ to manage/ remove users ")
					outs.append("ID--------------------------------------- name------------------------- create date---------- last use date-------- ")
					for ID in IDlist:
						temp = theDict['whitelist'][ID]
						out  = 										 '{:41s} '.format(ID)
						out += self.printColumns(temp,				 '{:30s}',	'name')
						out += self.printColumns(temp,				 '{:22s}',	'create date')
						out += self.printColumns(temp,				 '{:22s}',	'last use date')
						outs.append(out)
					outs.append("")
				outs.append("---- bridges detected on network:")
				for bridgeId in self.bridgesAvailable:
					outs.append("bridgeId: {}, ipAddress:{},  used in plugin:{}, BridgeNumber:{}".format(bridgeId, self.bridgesAvailable[bridgeId]['ipAddress'], self.bridgesAvailable[bridgeId]['linked'], self.bridgesAvailable[bridgeId]['hubNumber']))

				out = "\n".join(outs)+"\nDeviceList:"
				for dType in self.deviceList:
					out += "\n{:15} -- {}".format(dType, self.deviceList[dType])
				self.indiLOG.log(20,out)

			elif valuesDict['whatToPrint'].find("configJson") > -1:
				for hubNumber in self.ipAddresses:
					if hubNumber not in self.allV1Data: continue
					if "config" not in self.allV1Data[hubNumber]: continue
					self.indiLOG.log(20,"printHueData --- complete config bridge#: {}   json=\n{} ".format(hubNumber, json.dumps(self.allV1Data[hubNumber]['config'], indent=2, sort_keys=True)))


			elif valuesDict['whatToPrint'].find("configDict") > -1:
				for hubNumber in self.ipAddresses:
					if hubNumber not in self.allV1Data: continue
					if "config" not in self.allV1Data[hubNumber]: continue
					self.indiLOG.log(20,"printHueData --- complete Hue bridge info #{}   json=\n{} ".format(hubNumber, json.dumps(self.allV1Data[hubNumber], indent=2, sort_keys=True)))




			elif valuesDict['whatToPrint'] == "lights":
				hueIdToIndigoName, indigoNameToHueId = self.getIndigoDevDict("bulbId")

				outs = ['\n======================= print Hue Lights =====================']
				for hubNumber in sorted(self.ipAddresses):
					if valuesDict['whatToPrint'] not in self.allV1Data[hubNumber]: continue
					theDict = self.allV1Data[hubNumber][valuesDict['whatToPrint']]
					outs.append("==  Bridge:{}, ipNumber:{}, hostId:{}, paired:{}, #of lights:{}, sorted by:{}".format(hubNumber, self.ipAddresses[hubNumber],self.hostIds[hubNumber], self.paired[hubNumber], len(theDict), sortBy))
					outs.append(" ID ONoff Offln modelId--------- type--------------------- uniqueid------------------ SNumber Name------------------------------- ProductId-------------------- manufacturername------------- ProductName------------------ Group indigoDevName-----")

					if   sortBy in ['type','name','modelid']: 	IDlist = self.makeSortedIDList(theDict, sortBy)
					else:										IDlist = sorted(theDict, key=lambda key: int(key))

					for IDi in IDlist:
						ID = str(IDi)
						temp = theDict[ID]
						try:
							device = indigo.devices[hueIdToIndigoName[hubNumber][ID]]
							serialNumber = device.pluginProps.get("serialNumber","")
						except:
							serialNumber = ""
						out  = 										 '{:>3s} '.format(ID)
						if "state" in temp:
							out += self.printColumns(temp['state'],	 '  {:<4}',	'reachable')
							out += self.printColumns(temp['state'],	 '  {:<4}',	'on')
						else:
							out += 									 ' {:12s}'.format(' ')
						out += self.printColumns(temp,				 '{:17s}',	'modelid')
						out += self.printColumns(temp,				 '{:26s}',	'type')
						out += self.printColumns(temp,				 '{:27s}',	'uniqueid')
						out += "{:8s}".format(serialNumber)
						out += self.printColumns(temp,				 '{:36s}',	'name')
						out += self.printColumns(temp,				 '{:30s}',	'productid')
						out += self.printColumns(temp,				 '{:30s}',	'manufacturername')
						out += self.printColumns(temp,				 '{:30s}',	'productname')
						out += self.getMemberOfGroup(hubNumber, IDi, valuesDict['whatToPrint'])
						out += self.printColumns(hueIdToIndigoName[hubNumber], '{:20}',	ID)
						outs.append(out)
				self.indiLOG.log(20,"\n".join(outs))

			elif valuesDict['whatToPrint'] == "sensors":
				hueIdToIndigoName, indigoNameToHueId = self.getIndigoDevDict("sensorId")

				outs = ['\n======================= print Hue Sensors =====================']
				for hubNumber in sorted(self.ipAddresses):
					if valuesDict['whatToPrint'] not in self.allV1Data[hubNumber]: continue
					theDict = self.allV1Data[hubNumber][valuesDict['whatToPrint']]
					physicalSensors = 0
					for ii in theDict:
						if theDict[ii].get('type','').find("CLIPGenericStatus") ==-1:
							physicalSensors +=1

					outs.append( "==   Bridge:{}, ipNumber:{}, hostId:{}, paired:{}, #of phys:{}/Sensors:{}, sorted by:{}".format(hubNumber, self.ipAddresses[hubNumber],self.hostIds[hubNumber], self.paired[hubNumber], physicalSensors, len(theDict), sortBy))
					outs.append(" ID ONoff Reach Status lastupdated-------- modelid----------------------- type--------------- SNumber Name------------------------- productname------------------  manufacturername------------- Group Indigo Device")

					if   sortBy in ['type','name','modelid']: 	IDlist = self.makeSortedIDList(theDict, sortBy)
					else:										IDlist = sorted(theDict, key=lambda key: int(key))

					for IDi in IDlist:
						ID = str(IDi)
						try:
							device = indigo.devices[hueIdToIndigoName[hubNumber][ID]]
							serialNumber = device.pluginProps.get("serialNumber","")
						except:
							serialNumber = ""
						temp = theDict[ID]
						out  = 										 '{:>3s} '.format(ID)
						if "config" in temp:
							out += self.printColumns(temp['config'], '  {:<4}', 'on')
							out += self.printColumns(temp['config'], '  {:<4}', 'reachable')
						else:								  out += '{:<12}'.format(" ")
						if "state" in temp:
							out += self.printColumns(temp['state'],  '   {:<4}', 'status')
							out += self.printColumns(temp['state'],  '{:21s}',	'lastupdated')
						else:								  out += '{:24s}'.format(" ")
						out += self.printColumns(temp,				 '{:31s}',	'modelid')
						out += self.printColumns(temp,				 '{:20s}',	'type')
						out += "{:8s}".format(serialNumber)
						out += self.printColumns(temp,				 '{:30s}',	'name')
						out += self.printColumns(temp,				 '{:31s}',	'productname')
						out += self.printColumns(temp,				 '{:30s}',	'manufacturername')
						out += self.getMemberOfGroup(hubNumber, IDi, valuesDict['whatToPrint'])
						out += self.printColumns(hueIdToIndigoName[hubNumber], '{:20}', ID)
						outs.append(out)
				self.indiLOG.log(20,"\n".join(outs)+"\n")


			elif valuesDict['whatToPrint'] == "groups":
				hueIdToIndigoName, indigoNameToHueId = self.getIndigoDevDict("groupId")
				outs = ['\n======================= print Hue Groups =====================']
				for hubNumber in sorted(self.ipAddresses):
					if valuesDict['whatToPrint'] not in self.allV1Data[hubNumber]: continue
					theDict = self.allV1Data[hubNumber][valuesDict['whatToPrint']]
					outs.append("==  Bridge: {}, ipNumber: {}, hostId: {}, #of Groups: {}, paired: {}, sortedby: {}".format(hubNumber, self.ipAddresses[hubNumber],self.hostIds[hubNumber], len(theDict), self.paired[hubNumber], sortBy))
					outs.append(" ID Name------------------------- Name------- Lights---------------------------- IndigoDevName------ ")

					if   sortBy in ['type','name']: 	IDlist = self.makeSortedIDList(theDict, sortBy)
					else:							IDlist = sorted(theDict, key=lambda key: int(key))

					for IDi in IDlist:
						ID = str(IDi)
						temp = theDict[ID]
						out  = 										 '{:>3s} '.format(ID)
						out += self.printColumns(temp,				 '{:30s}',	'name')
						out += self.printColumns(temp,				 '{:12s}',	'type')
						if "lights" in temp:
							out += "{:35s}".format(",".join(sorted(temp['lights'])))
						out += self.printColumns(hueIdToIndigoName[hubNumber],		 '{:<20}',	ID)
						outs.append(out)
				self.indiLOG.log(20,"\n".join(outs)+"\n")


			elif valuesDict['whatToPrint'] == "scenes":
				outs = ['\n======================= print Hue Scenes =====================']
				for hubNumber in sorted(self.ipAddresses):
					if valuesDict['whatToPrint'] not in self.allV1Data[hubNumber]: continue
					theDict = self.allV1Data[hubNumber][valuesDict['whatToPrint']]
					outs.append("== Bridge: {}, ipNumber: {}, hostId: {}, #of Scenes: {}, paired: {}, sortedby: {}".format(hubNumber, self.ipAddresses[hubNumber],self.hostIds[hubNumber], len(theDict), self.paired[hubNumber], sortBy))
					outs.append("ID-------------- Group Type---------- Lights---------------------------- Name------------------------- ")

					if   sortBy in['name']:	IDlist = self.makeSortedIDList(theDict, sortBy)
					else:					IDlist = sorted(theDict, key=lambda key: key)

					for ID in IDlist:
						temp = theDict[ID]
						out  = 										 '{:16s} '.format(ID)
						out += self.printColumns(temp,				 '{:6s}',	'group')
						out += self.printColumns(temp,				 '{:15s}',	'type')
						if "lights" in temp:
							out += "{:35s}".format(",".join(sorted(temp['lights'])))
						out += self.printColumns(temp,				 '{:30s}',	'name')
						outs.append(out)
				self.indiLOG.log(20,"\n".join(outs)+"\n")


			elif valuesDict['whatToPrint'] == "v2scenes":
				outs = ['\n======================= print Hue Scenes (api v2) =====================']
				head = "ID---------------------------------- Name on bridge                 TYPE     Scene type        Lights"
				for hubNumber in sorted(self.ipAddresses):
					if self.apiVersion[hubNumber] != "2": continue
					self.hubNumberSelected = hubNumber
					xList = self.sceneListGenerator(verbose=True)
					outs.append("== Bridge: {}, ipNumber: {}, hostId: {}, #of Scenes: {}, paired: {}".format(hubNumber, self.ipAddresses[hubNumber],self.hostIds[hubNumber], len(xList), self.paired[hubNumber]))
					outs.append(head)
					for xx in xList:
						sceneId = xx[0]
						text = xx[1]
						out  = '{:21s} '.format(sceneId)
						out += text
						outs.append(out)
					outs.append(head)
				self.indiLOG.log(20,"\n".join(outs)+"\n")


			elif valuesDict['whatToPrint'] == "resourcelinks":
				outs = ['\n======================= print Hue resourcelinks =====================']
				for hubNumber in sorted(self.ipAddresses):
					if valuesDict['whatToPrint'] not in self.allV1Data[hubNumber]: continue
					theDict = self.allV1Data[hubNumber][valuesDict['whatToPrint']]
					outs.append("== Bridge: {}, ipNumber: {}, hostId: {}, #of Scenes: {}, paired: {}, sortedby: {}".format(hubNumber, self.ipAddresses[hubNumber],self.hostIds[hubNumber], len(theDict), self.paired[hubNumber], sortBy))
					outs.append("ID--------- Name-------------------------- Type- Links- description------------------ ")

					if   sortBy in['name']:	IDlist = self.makeSortedIDList(theDict, sortBy)
					else:					IDlist = sorted(theDict, key=lambda key: int(key))

					for ID in IDlist:
						temp = theDict[ID]
						out  = 										 '{:12s} '.format(ID)
						out += self.printColumns(temp,				 '{:30s}',	'name')
						out += self.printColumns(temp,				 '{:6s}',	'type')
						out += '{:>4d}   '.format(len(temp['links']))
						out += self.printColumns(temp,				 '{:30s}',	'description')
						outs.append(out)
				self.indiLOG.log(20,"\n".join(outs)+"\n")


			elif valuesDict['whatToPrint'] == "rules":
				outs = ['\n======================= print Hue Rules =====================']
				for hubNumber in sorted(self.ipAddresses):
					if valuesDict['whatToPrint'] not in self.allV1Data[hubNumber]: continue
					theDict = self.allV1Data[hubNumber][valuesDict['whatToPrint']]
					outs.append("== Bridge: {}, ipNumber: {}, hostId: {}, #of Scenes: {}, paired: {}, sortedby: {}".format(hubNumber, self.ipAddresses[hubNumber],self.hostIds[hubNumber], len(theDict), self.paired[hubNumber], sortBy))
					outs.append("ID- Name------------------------------ Status--------- recycle last triggered----    <Actions>          <Conditions>")

					if   sortBy in['name']:	IDlist = self.makeSortedIDList(theDict, sortBy)
					else:					IDlist = sorted(theDict, key=lambda key: int(key))

					for ID in IDlist:
						temp = theDict[ID]
						out  = 										 '{:>3s} '.format(ID)
						out += self.printColumns(temp,				 '{:35s}',	'name')
						out += self.printColumns(temp,				 '{:16s}',	'status')
						out += self.printColumns(temp,				 '  {:<5} ',	'recycle')
						out += self.printColumns(temp,				 '{:22s}',	'lasttriggered')
						out += self.printColumns(temp,				 '<{:}> ',		'actions')
						out += self.printColumns(temp,				 ' <{:}> ',		'conditions')
						outs.append(out)
				self.indiLOG.log(20,"\n".join(outs)+"\n")


			elif valuesDict['whatToPrint'] == "schedules":
				outs = ['\n======================= print Hue Schedules =====================']
				for hubNumber in sorted(self.ipAddresses):
					if valuesDict['whatToPrint'] not in self.allV1Data[hubNumber]: continue
					theDict = self.allV1Data[hubNumber][valuesDict['whatToPrint']]
					outs.append("== Bridge: {}, ipNumber: {}, hostId: {}, #of Scenes: {}, paired: {}, sortedby: {}".format(hubNumber, self.ipAddresses[hubNumber],self.hostIds[hubNumber], len(theDict), self.paired[hubNumber], sortBy))
					outs.append("ID- Name------------------------- Status--- starttime ------- ")

					if   sortBy in['name']:	IDlist = self.makeSortedIDList(theDict, sortBy)
					else:					IDlist = sorted(theDict, key=lambda key: int(key))

					for ID in IDlist:
						temp = theDict[ID]
						out  = 										 '{:>3s} '.format(ID)
						out += self.printColumns(temp,				 '{:30s}',	'name')
						out += self.printColumns(temp,				 '{:10s}',	'status')
						out += self.printColumns(temp,				 '{:22s}',	'starttime')
						outs.append(out)
				self.indiLOG.log(20,"\n".join(outs)+"\n")


			elif valuesDict['whatToPrint'] == "NoHudevice":
				out = ""
				out += "\n======================= print Hue {} =====================".format(valuesDict['whatToPrint'])
				anyorphan = 0
				tests = [['bulbId','lights'],['groupId','groups'],['sensorId','sensors']]
				for tt in tests:
					for hubNumber in self.allV1Data:
						if "config" not in self.allV1Data[hubNumber]: continue
						# go through all indigop devices
						for indigoId in self.deviceCopiesFromIndigo:
							dev = self.deviceCopiesFromIndigo[indigoId]
							hueIdToFind = dev.states.get("id_v1","None")
							if hueIdToFind.find("None") >-1  or hueIdToFind == "": continue
							idNumber = hueIdToFind.split("/")
							if len(idNumber) !=3: continue
							if dev.states.get("bridge","")  != hubNumber: continue
							if tt[0] in dev.pluginProps:
								if idNumber[-1] not in self.allV1Data[hubNumber][tt[1]]:
									anyorphan += 1
									out += "\n orphan indigo {:7s} device: == {:47s} ==   ID:{:3} does not exist on bridge: {} - {}".format(tt[1], dev.name, hueIdToFind, hubNumber, self.ipAddresses[hubNumber])
				out += "\n======================= print Hue {} END =================".format(valuesDict['whatToPrint'])

				if anyorphan > 0 or menuItem == "printHueDataMenu":
					self.indiLOG.log(20,out)
					self.checkMissing()
				elif menuItem == "printHueDataMenu":
					out = ""
					out += "\n======================= print Hue {} =====================".format(valuesDict['whatToPrint'])
					out += "\n     no Indigo devices found that have no corrsponding Hue device "
					out += "\n======================= print Hue {} END =================".format(valuesDict['whatToPrint'])
					self.indiLOG.log(20,out)


			elif valuesDict['whatToPrint'] == "NoIndigoDevice":
				out = ""
				out += "\n======================= print Hue {} =====================".format(valuesDict['whatToPrint'])
				anyorphan = 0
				HIT =  self.getIndigoHIT([['bulbId','lights'],['groupId','groups'],['sensorId','sensors']])
				#self.indiLOG.log(20,"HIT: {}".format(HIT))
				for hubNumber in self.allV1Data:
					if self.apiVersion[hubNumber] == "2": continue
					if "config" not in self.allV1Data[hubNumber]: continue
					#self.indiLOG.log(20,"H:{}".format(hubNumber))
					for idX, hType in [['bulbId','lights'],['groupId','groups'],['sensorId','sensors']]:
						#self.indiLOG.log(20,"idX:{} hType:{}".format(idX, hType))
						if hType not in self.allV1Data[hubNumber]: continue
						for ID in self.allV1Data[hubNumber][hType]:
							test = hType+"-"+hubNumber+"-"+ID
							#self.indiLOG.log(20,test)
							if test in HIT: continue
							if menuItem == "OnlySupportedDevices":
								if (
										self.allV1Data[hubNumber][hType][ID].get('type',"xxx") not in kSupportedSensorTypes and
										self.allV1Data[hubNumber][hType][ID].get('type',"xxx") not in kmapHueTypeToIndigoDevType and
										self.allV1Data[hubNumber][hType][ID].get('type',"xxx") not in kmapHueTypeToIndigoDevType
									):
										continue
							if hType == "sensors" and self.allV1Data[hubNumber][hType][ID].get('type',"xxx") not in kSupportedSensorTypes:
								addText = "--- Plugin does not support THIS Hue device type"
							else: addText = "====  missing in Indigo:  use menu \"Add New Devices on Hue Bridge to Indigo...\" or create manually"
							theName = self.allV1Data[hubNumber][hType][ID].get('name',"")
							out += "\nNo corresponding indigo dev for   Bridge#:{:}   type:{:7s},   ID:{:3}   {:32} {:}".format(hubNumber, hType, ID, theName, addText)
							anyorphan +=1
				out += "\n======================= print Hue {} END =================".format(valuesDict['whatToPrint'])

				if anyorphan > 0 or menuItem == "printHueDataMenu":
					self.indiLOG.log(20,out)
				elif menuItem == "printHueDataMenu":
					out = ""
					out += "\n======================= print Hue {} =====================".format(valuesDict['whatToPrint'])
					out += "\n     no Hue devices found that have no corrsponding Indigo device "
					out += "\n======================= print Hue {} END =================".format(valuesDict['whatToPrint'])
					self.indiLOG.log(20,out)




			elif valuesDict['whatToPrint'].find("mappingOfNames") >-1:
				out = ""
				out += "\n======================== mapping of light devtypes     ====================="
				#		  1234567890123456789012345 1234567890123456789012345 1234567890123456789012345678901234567890012345678901234567890
				out += "\n------hue dev type------- -----indigo devType------ --------------------indigo dev type Name---------------------"
				for hdevType in  kmapHueTypeToIndigoDevType:
					idevTypes = kmapHueTypeToIndigoDevType[hdevType]
					for idevType in  idevTypes:
						out+= "\n{:25s} {:25s} {:60s}".format(hdevType, idevType,kmapIndigodevTypeToIndigofulldevType[idevType])
				out += "\n======================= mapping of light devtypes END ====================="
				self.indiLOG.log(20,out)




			elif valuesDict['whatToPrint'].find("lightsDict") >-1:
				tag = valuesDict['whatToPrint'].split('Dict')[0]
				for hubNumber in  self.allV1Data:
					out = "printHueData ---hub:{}, {} \n".format(hubNumber,tag)
					for ID in self.allV1Data[hubNumber][tag]:
						out+= "{}: {} \n".format( ID, self.allV1Data[hubNumber][tag][ID])
					self.indiLOG.log(20,out)

			elif valuesDict['whatToPrint'].find("sensorsDict") >-1:
				tag = valuesDict['whatToPrint'].split('Dict')[0]
				for hubNumber in  self.allV1Data:
					out = "printHueData ---hub:{}, {} \n".format(hubNumber,tag)
					for ID in self.allV1Data[hubNumber][tag]:
						out+= "{}: {} \n".format( ID, self.allV1Data[hubNumber][tag][ID])
					self.indiLOG.log(20,out)

			elif valuesDict['whatToPrint'].find("pluginPrefs") >-1:
					self.indiLOG.log(20, "plugin preferences:\n{}".format(self.pluginPrefs) )

			elif valuesDict['whatToPrint'].find("specific") >-1:
				whatToPrint = valuesDict['whatToPrint'].lower().split("specific")[1]
				xxx =  valuesDict[whatToPrint].split("-")
				if len(xxx) >1:
					hubNumber = xxx[-1]
					ID = "-".join(xxx[:-1])
					#self.indiLOG.log(30,"printHueData --- xxx {}, hub:{}, ID:{}".format(xxx, hubNumber, ID))
				else:
					self.indiLOG.log(30,"printHueData --- split (-) error, not enough data >{}<, try other selection".format(valuesDict))
					return valuesDict

				if whatToPrint not in self.allV1Data[hubNumber]:
					self.indiLOG.log(30,"ERROR printHueData --- bad input :{}".format(valuesDict))
					return valuesDict

				if	 whatToPrint == "lights":	idType = "bulbId"
				elif whatToPrint == "groups":	idType = "groupId"
				elif whatToPrint == "sensors":	idType = "sensorId"
				elif whatToPrint == "scenes":	idType = "sceneId"
				else: idType = ""
				self.indiLOG.log(20,"printHueData --- {}: Bridge:{}, {}={}: Hue-Dict\n{} ".format(whatToPrint, hubNumber, idType, ID, json.dumps(self.allV1Data[hubNumber][whatToPrint][ID], indent=2, sort_keys=True)))
				if idType != "":
					devFound = False
					for devId in self.deviceList:
						try:
							dev = self.deviceCopiesFromIndigo[devId]
							props = dev.pluginProps
							if dev.states.get('bridge',"") == hubNumber and idType in props and props[idType] == ID:
								self.indiLOG.log(20,"printHueData --- {}, indigo props:\n{} ".format(dev.name, props))
								self.indiLOG.log(20,"printHueData --- {}, indigo states:\n{} ".format(dev.name, dev.states))
								devFound = True
								break
						except	Exception:
							self.indiLOG.log(40,"", exc_info=True)
					if not devFound:
								self.indiLOG.log(20,"printHueData --- *****  has not indigo device assigned *****")
		except	Exception:
			self.indiLOG.log(40,"", exc_info=True)

		return valuesDict


	# format columns
	########################################
	def printColumns(self, theDict, formatString, itemToPrint ):
		"""
		Return a formatted string for a dict value or a blank if the key is absent.

		Args:
		    theDict (dict): data dictionary to check or print
		    formatString (str): format string for column output
		    itemToPrint (str): key of the item to print from the dictionary

		Returns:
		    None
		"""
		if itemToPrint in theDict:	return formatString.format(theDict[itemToPrint])
		else:						return formatString.format(" ")


####--------------------------- utils -----------------------------------####

	# getDeviceIdAndType
	########################################
	def getDeviceIdAndType(self, device):
		"""
		Return the Hue device ID and type string for a given Indigo device based on its deviceTypeId.

		Args:
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    tuple: (str hueDeviceId, str deviceType) for the Indigo device
		"""
		try:
			# Act based on device type.
			if device.deviceTypeId == "hueGroup":
				# Sanity check on group ID
				groupId = device.pluginProps.get('groupId', None)
				if groupId is None or groupId == 0:
					self.doErrorLog("No group ID selected for device \"{}\". Check settings for this device and select a Hue Group to control.".format(device.name))
					return None, None
				return groupId, "hueGroup"
				
			elif device.deviceTypeId == "hueAmbiance":
				# Sanity check on bulb ID
				bulbId = device.pluginProps.get('bulbId', None)
				if bulbId is None or bulbId == 0:
					self.doErrorLog("No bulb ID selected for device \"{}\". Check settings for this device and select a Hue Device to control.".format(device.name))
					return None, None
				return bulbId, "hueAmbiance"
				
			elif device.deviceTypeId == "hueLightStrips":
				# Sanity check on bulb ID
				bulbId = device.pluginProps.get('bulbId', None)
				if bulbId is None or bulbId == 0:
					self.doErrorLog("No bulb ID selected for device \"{}\". Check settings for this device and select a Hue Device to control.".format(device.name))
					return None, None
				return bulbId, "hueLightStrips"
				
			elif device.deviceTypeId == "hueLivingColorsBloom":
				# Sanity check on bulb ID
				bulbId = device.pluginProps.get('bulbId', None)
				if bulbId is None or bulbId == 0:
					self.doErrorLog("No bulb ID selected for device \"{}\". Check settings for this device and select a Hue Device to control.".format(device.name))
					return None, None
				return bulbId, "hueLivingColorsBloom"
				
			elif device.deviceTypeId == "hueLivingWhites":
				# Sanity check on bulb ID
				bulbId = device.pluginProps.get('bulbId', None)
				if bulbId is None or bulbId == 0:
					self.doErrorLog("No bulb ID selected for device \"{}\". Check settings for this device and select a Hue Device to control.".format(device.name))
					return None, None
				return bulbId, "hueLivingWhites"
				
			elif device.deviceTypeId == "hueOnOffDevice":
				# Sanity check on bulb ID
				bulbId = device.pluginProps.get('bulbId', None)
				if bulbId is None or bulbId == 0:
					self.doErrorLog("No bulb ID selected for device \"{}\". Check settings for this device and select a Hue Device to control.".format(device.name))
					return None, None
				return bulbId, "hueOnOffDevice"
				
			elif device.deviceTypeId == "hueAttributeController":
				# Sanity check on bulb ID
				bulbId = device.pluginProps.get('bulbDeviceId', None)
				if bulbId is None or bulbId == 0:
					self.doErrorLog("No bulb ID selected for device \"{}\". Check settings for this device and select a Hue Device to control.".format(device.name))
					return None, None
				return bulbId, "hueAttributeController"

			else:
				# Sanity check on bulb ID
				bulbId = device.pluginProps.get('bulbId', None)
				if bulbId is None or bulbId == 0:
					self.doErrorLog("No bulb ID selected for device \"{}\". Check settings for this device and select a Hue Device to control.".format(device.name))
					return None, None
				return bulbId, "hueBulb"
				
		except	Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return None, None


	# nake a sorted list for the key
	########################################
	def makeSortedIDList(self, theDict, sortBy):
		"""
		Return a list of dict keys sorted by a given field value within each entry.

		Args:
		    theDict (dict): data dictionary to check or print
		    sortBy (str): key to sort the ID list by

		Returns:
		    list: sorted list of Hue device ID strings
		"""
		IDlist= list()
		zz= list()
		for ID in theDict:
			if sortBy in theDict[ID]:
				zz.append( theDict[ID][sortBy] +";"+ID)
			else:
				zz.append( " " +";"+ID)

		for xx in sorted(zz):
			IDlist.append(xx.split(";")[1])

		return IDlist


	# mmke a list of group members
	########################################
	def getMemberOfGroup(self, hubNumber, thisDev, thisType):
		"""
		Return a comma-separated string of group IDs that contain a given device ID.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    thisDev (indigo.device): the device to check membership for
		    thisType (str): the Hue device type string

		Returns:
		    str: comma-separated group IDs the device belongs to
		"""

		out = ""
		theDict = self.allV1Data[hubNumber]['groups']
		IDlist = sorted(theDict, key=lambda key: int(key))
		for IDi in IDlist:
			ID = str(IDi)
			temp = theDict[ID]
			if thisType in temp:
				if thisDev in temp[thisType]:
					out += "{},".format(ID)
			else: pass
		return "{:6s}".format(out.strip(","))


	# nake a dict of hue indigo devices {id:indigoName} for specific dev types
	########################################
	def getIndigoDevDict(self, typeName):
		"""
		Build bidirectional dicts mapping Hue IDs to Indigo device IDs for a given prop type.

		Args:
		    typeName (str): the Indigo device type category string

		Returns:
		    tuple: (dict hueIdToIndigoName, dict indigoNameToHueId) bidirectional lookup dicts
		"""
		hueIdToIndigoName = dict()
		indigoNameToHueId = dict()
		for hubNumber in self.ipAddresses:
			hueIdToIndigoName[hubNumber] = dict()
			indigoNameToHueId[hubNumber] = dict()
		for devId in self.deviceCopiesFromIndigo:
			dev = self.deviceCopiesFromIndigo[devId]
			props = dev.pluginProps
			if typeName in props:
				hubNumber = dev.states.get('bridge', "0")
				if hubNumber in hueIdToIndigoName:
					# 11 --> dev name
					hueIdToIndigoName[hubNumber][props[typeName]] = dev.id
					indigoNameToHueId[hubNumber][dev.name] = props[typeName]
		return hueIdToIndigoName, indigoNameToHueId


	# make a list of hue indigo devices
	########################################
	def getIndigoHIT(self, IdType):
		"""
		Return a list of type-hubNumber-id strings for all Indigo Hue devices matching given ID types.

		Args:
		    IdType (str): the Hue ID type category string

		Returns:
		    list: list of 'type-hubNumber-id' strings for all matching devices
		"""
		xList = list()
		for devId in self.deviceCopiesFromIndigo:
			dev  = self.deviceCopiesFromIndigo[devId]
			H = dev.states.get('bridge', "-1")
			props = dev.pluginProps
			for idX, hType in IdType:
				if idX in props:
					T = hType
					I = str(props.get(idX,''))
					xList.append(T+"-"+H+"-"+I)

		return xList


####-----------------	 ---------

	# completePath
	########################################
	def completePath(self,inPath):
		"""
		Ensure a directory path string ends with a trailing slash.

		Args:
		    inPath (str): partial path to complete with plugin directory prefix

		Returns:
		    str: the completed path string with plugin directory prefix
		"""
		if len(inPath) == 0: return ""
		if inPath == " ":	 return ""
		if inPath[-1] != "/": inPath +="/"
		return inPath


####-----------------	 ---------
	# Toggle Debug Logging Menu Action .. not used anymore
	########################################
	def setDebugAreas(self, valuesDict, item=""):
		"""
		Toggle the global debug-all flag in plugin preferences.

		Args:
		    valuesDict (indigo.Dict): UI values dictionary from the dialog or action config
		    item (str, default ""): optional callback item argument

		Returns:
		    None
		"""
		self.getDebugLevels( useMe={"debugall": not self.pluginPrefs['debugall']} )
		self.pluginPrefs['debugall'] = not self.pluginPrefs.get('debugall',False)
		return

	# getDebugLevels
	########################################
	def getDebugLevels(self, useMe=None):
		"""
		Read debug area preferences and populate the self.debugLevel list accordingly.

		Args:
		    useMe (indigo.Dict, default None): optional values dict to read debug levels from

		Returns:
		    None
		"""
		try:
			if useMe is None or useMe == dict(): useMe = self.pluginPrefs	# no dict passed → read from stored prefs
			self.debugLevel	= list()
			for d in _debugAreas:
				if useMe.get('debug'+d, kDefaultPluginPrefs.get('debug'+d, False)): self.debugLevel.append(d)
			self.showLoginTest = useMe.get("showLoginTest", kDefaultPluginPrefs["showLoginTest"])

			self.indiLOG.log(20,"debug areas:{}".format(self.debugLevel))
		except Exception:
			self.indiLOG.log(50,"Error in startup of plugin, plugin prefs are wrong", exc_info=True)
		return

	# decideMyLog
	########################################
	def decideMyLog(self, msgArea):
		"""
		Return True if the given message area matches an active debug level.

		Args:
		    msgArea (str): the debug area name to check

		Returns:
		    bool: True if successful or condition met, False otherwise
		"""
		try:
			if msgArea	 == "all" or "all" in self.debugLevel:	 return True
			if msgArea	 == ""	  and "all" not in self.debugLevel: return False
			if msgArea in self.debugLevel:							 return True
			return False
		except	Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return False


####----------------- throttled error logging (one gate for the whole plugin) ----------------

	# doErrorLog
	########################################
	def doErrorLog(self, errorText, level=40, force=False, key=None, throttleSecs=None, exc_info=False):
		"""
		Log an error, throttled so a persistent condition (e.g. a bridge that stays down) does not spam the
		log. Errors are grouped by `key`; a given key is logged at most once per `throttleSecs` (defaults to
		self.deltaRefresh['error'], ~5 min). Repeats inside the window are counted and reported with the next
		emission, and the trailing repeats of a condition that then clears are flushed by flushErrorThrottle()
		(called from the main loop). This is the one general gate for error logging.

		IMPORTANT: when the message embeds a value that changes every call (a device/bridge response, a state
		dict, ...), pass an explicit, stable `key` (e.g. key="switchFail-"+device.name) so the bucket is the
		*condition*, not the interpolated text. Otherwise every occurrence is its own bucket: nothing is
		throttled and a new entry leaks into _errorThrottle each time.

		Args:
		    errorText (str): the error message text to log
		    level (int, default 40): the logging level (e.g. 40 = ERROR, 30 = WARNING)
		    force (bool, default False): if True, log now regardless of the throttle
		    key (str, default None): throttle bucket; None -> use errorText (so identical repeats collapse)
		    throttleSecs (float, default None): min seconds between emissions for this key; None -> deltaRefresh['error']
		    exc_info (bool, default False): pass through to the logger so a traceback can be attached, still throttled

		Returns:
		    str: errorText (so callers can reuse it, e.g. for an errorsDict, whether or not it was logged)
		"""
		try:
			now = time.time()
			if throttleSecs is None:
				throttleSecs = self.deltaRefresh.get('error', 300)
			k = key if key is not None else errorText
			with self._errorThrottleLock:
				rec = self._errorThrottle.get(k)
				emit = force or rec is None or (now - rec['last']) >= throttleSecs
				if emit:
					suppressed = rec['suppressed'] if rec else 0
					msg = errorText if suppressed == 0 else "{}   (+{} repeats in last {:.0f}s)".format(errorText, suppressed, now - rec['last'])
					self._errorThrottle[k] = {'last': now, 'suppressed': 0, 'text': errorText, 'level': level, 'throttle': throttleSecs}
				else:
					rec['suppressed'] += 1
					rec['text'], rec['level'], rec['throttle'] = errorText, level, throttleSecs
			if emit:
				self.indiLOG.log(level, msg, exc_info=exc_info)
		except Exception:
			try: self.indiLOG.log(level, errorText, exc_info=exc_info)
			except Exception: pass
		return errorText

	# flushErrorThrottle
	########################################
	def flushErrorThrottle(self):
		"""
		Periodic sweep of the doErrorLog buckets (called from the main loop):
		  - emit the trailing "(+N repeats ...)" summary for a condition that has gone quiet, so the final
		    suppressed repeats are not lost when it stops recurring;
		  - evict buckets that have been idle for a long time, so _errorThrottle cannot grow without bound.

		Returns:
		    None
		"""
		try:
			now = time.time()
			pending = []
			with self._errorThrottleLock:
				for k in list(self._errorThrottle.keys()):
					rec = self._errorThrottle[k]
					idle = now - rec['last']
					if rec['suppressed'] > 0 and idle >= rec.get('throttle', 300):
						pending.append((rec.get('level', 40), "{}   (+{} repeats in last {:.0f}s)".format(rec.get('text', k), rec['suppressed'], idle)))
						rec['last'], rec['suppressed'] = now, 0
					elif rec['suppressed'] == 0 and idle >= max(rec.get('throttle', 300) * 4, 3600):
						del self._errorThrottle[k]
			for level, msg in pending:
				self.indiLOG.log(level, msg)
		except Exception:
			self.indiLOG.log(40, "", exc_info=True)

	# normalizeHue
	########################################
	def normalizeHue(self, hueIn, device):
		"""
		Convert a Hue-scale hue value (0-65535) to a 0-360 degree value.

		Args:
		    hueIn (float): the raw Hue bridge hue value (0–65535)
		    device (indigo.device): the Indigo device object being acted upon

		Returns:
		    float: hue value normalized to 0–360 degrees
		"""
		# hue should be <=0 Hue <65535 --  to catch anythig close, set number a little lower for logging.
		if hueIn >= 65536 or hueIn < 0:
			self.indiLOG.log(10,"device:{:35} has hue:{} > 65500, called from:{} @line:{}".format(device.name, hueIn, inspect.stack()[1][3],inspect.stack()[1][2] ))
		return 	max(0,min(360,(int(round(hueIn / 182.0416666668)))))

	# isvalidIP
	########################################
	def isvalidIP(self, ip0):
		"""
		Validate that a string is a valid IPv4 address with four octets between 0-255.

		Args:
		    ip0 (str): the IP address string to validate

		Returns:
		    bool: True if successful or condition met, False otherwise
		"""
		try:
			if ip0 == "localhost": 							return True

			ipx = ip0.split(".")
			if len(ipx) != 4:								return False
			if ipx[0] == "0":								return False

			else:
				for ip in ipx:
					try:
						if int(ip) < 0 or  int(ip) > 255: 	return False
					except:
															return False
			if True:										return True

		except:
			pass
		return False


	# get ip numbers etc
	########################################
	def getadresses(self, hubNumber):
		"""
		Return ipAddress and hostId for a bridge with error codes if config is missing.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')

		Returns:
		    tuple: (str ipAddress, str hostId) for the given hub number
		"""
		ipAddress = self.ipAddresses[hubNumber]
		if ipAddress is None:
			self.doErrorLog("bridge {}: no IP address set. Set it in the Hue Lights config (My Settings page at http://www.meethue.com).".format(hubNumber), key="noIP-"+str(hubNumber))
			return 0,0,1
		if not self.isvalidIP(ipAddress):
			self.doErrorLog("bridge {}: configured IP address >>{}<< is not valid. Fix it in the Hue Lights config.".format(hubNumber, ipAddress), key="badIP-"+str(hubNumber))
			return 0,0,1
		if hubNumber not in self.hostIds:
			return 0,0,2
		return ipAddress, self.hostIds[hubNumber], 0


####-------------------------------------------------------------------------####

####-------------------------------------------------------------------------####

	# openEncoding
	########################################
	def openEncoding(self, ff, readOrWrite):
		"""
		Open a file with UTF-8 encoding compatibly for both Python 2 and 3.

		Args:
		    ff (str): file path to open
		    readOrWrite (str): 'r' to read or 'w' to write

		Returns:
		    file: the opened file object with the appropriate encoding
		"""

		if sys.version_info[0]  > 2:
			return open( ff, readOrWrite, encoding="utf-8")
		else:
			return codecs.open( ff ,readOrWrite, "utf-8")

	# baseHTTPAddress
	########################################
	def baseHTTPAddress(self, hubNumber):
		"""
		Return the base HTTP URL for V1 API calls for a given bridge.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')

		Returns:
		    tuple: (bool success, dict responseData, indigo.Dict errorsDict)
		"""
		if hubNumber in self.ipAddresses:
			return self.httpS[self.hubVersion[hubNumber]]+"://{}/api/{}".format(self.ipAddresses[hubNumber], self.hostIds[hubNumber])
		else:
			return self.httpS[self.hubVersion['0']]+"://{}/api/{}".format(self.ipAddresses['0'], self.hostIds['0'])


####-------------------------------------------------------------------------####

	# setlastBatteryReplaced
	########################################
	def setlastBatteryReplaced(self, device, batL):
		"""
		Record the current datetime to the lastBatteryReplaced state when battery is at 100%.

		Args:
		    device (indigo.device): the Indigo device object being acted upon
		    batL (int): battery level percentage

		Returns:
		    None
		"""
		try:
			if "lastBatteryReplaced"  not in device.states: return
			if "batteryLevel"  not in device.states: return
			if batL == "": return

			# remember the last datetime when batlevel was 100%
			if len(device.states['lastBatteryReplaced']) < 5:
				self.updateDeviceState(device, "lastBatteryReplaced",	datetime.datetime.now().strftime(_defaultDateStampFormat))
				return

			if  batL == 100:
				if len(str(device.states['batteryLevel'])) < 1:# empty
					self.updateDeviceState(device, "lastBatteryReplaced",	datetime.datetime.now().strftime(_defaultDateStampFormat))

				elif device.states['batteryLevel'] < batL: # update if new 100%
					self.updateDeviceState(device, "lastBatteryReplaced",	datetime.datetime.now().strftime(_defaultDateStampFormat))
		except Exception as e:
			if str(e).find("None") == -1: self.indiLOG.log(40,"", exc_info=True)


####---------------------------receive events  ---------------------------------####

	######################
	########################################
	def checkIfListenerIsRunning(self, onlyThisOne=None):
		"""
		Start or restart the HueEvL (Hue Event Listener)  thread for V2 bridges that need it.

		Args:
		    onlyThisOne (str, default None): if set, only check/restart the listener for this hub number

		Returns:
		    None
		"""
		if time.time() - self.lastCheckifListenerIsRunning < 10: return 
		self.lastCheckifListenerIsRunning = time.time()

		for hubNumber in self.ipAddresses:
			if onlyThisOne is not None and onlyThisOne != hubNumber: continue
			if not self.hubIsEnabled[hubNumber]: 			continue
			if hubNumber not in self.apiVersion: 			continue
			if not self.hubIsEnabled[hubNumber]: 			continue 
			if hubNumber not in self.hostIds: 				continue
			if self.apiVersion.get(hubNumber,"") != "2": 	continue
			
			if hubNumber in self.listenThread:
				# A quiet EventStream is NOT a failure — the Pro bridge legitimately sends no events for long
				# periods. Dead connections are detected by TCP keepalive on the SSE socket (see listenToEvents),
				# not by the absence of Hue events, so we do NOT restart just because the stream has been silent.
				# Still restart if the configured keepalive/restart threshold changed, so a fresh session bakes
				# in the new value (no plugin reload needed).
				if self.listenThread[hubNumber].get('restartSecs', self.NumberOfSecondsEventRestart) != self.NumberOfSecondsEventRestart:
					self.stop_listener(hubNumber, reason="restart threshold changed {}s -> {}s".format(self.listenThread[hubNumber].get('restartSecs'), self.NumberOfSecondsEventRestart))

			if hubNumber not in self.listenThread:
				if self.decideMyLog("EventApi"): self.indiLOG.log(self.sendDeviceUpdatesTo,"execEventlogging hubNumber:{}".format(hubNumber) )
				self.listenThread[hubNumber] = {
					'lastMessage':  time.time() + 10,
					'status':       "run",
					'fileName':     self.indigoPreferencesPluginDir + "hueEvents.json",
					'stop_event':   threading.Event(),
					'response':     None,
					'stopIsActive': False,
					'restartSecs':  self.NumberOfSecondsEventRestart,	# keepalive threshold baked into this listener's session
					}
				self.listenThread[hubNumber]['thread'] =  threading.Thread(name='listenToEvents', target=self.listenToEvents, args=(hubNumber, self.listenThread[hubNumber]['stop_event'],))
				self.listenThread[hubNumber]['thread'].start()
		return


	# --- Stop (call this whenever you want to stop) ---
	########################################
	def stop_listener(self, hubNumber, reason=""):
		"""
		Signal the HueEvL event listener thread to stop and invoke cleanup.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    reason (str, default ""): reason string logged when stopping the listener

		Returns:
		    None
		"""
		self.indiLOG.log(20,f"Stopping api v2 listener...bridge {hubNumber} -> {self.ipAddresses[hubNumber]};  because:{reason}")
		if hubNumber not in self.listenThread: return
		if self.listenThread[hubNumber]["stopIsActive"]: return
		self.listenThread[hubNumber]["stopIsActive"]  = True
		self.listenThread[hubNumber]['status']  = "stop"
		self.listenThread[hubNumber]['stop_event'].set()
		response = self.listenThread[hubNumber].get('response')
		if response is not None:
			# Close in a helper thread: closing an SSL socket that the listener thread is
			# blocked reading waits on the SSL lock until that read times out (minutes) —
			# doing it inline stalled the whole plugin loop for up to NumberOfSecondsEventTimeOut.
			def _closeResponse(r=response):
				try: r.close()
				except Exception: pass
			threading.Thread(name='closeListenerResponse', target=_closeResponse, daemon=True).start()
		self.listenerCleanup(hubNumber)

	# --- clean up listener stop 
	########################################
	def listenerCleanup(self, hubNumber):
		"""
		Wait for the listener thread to finish and remove it from listenThread dict.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')

		Returns:
		    None
		"""
		if hubNumber not in self.listenThread: return
		
		thread = self.listenThread[hubNumber]['thread']
		if thread is not threading.current_thread():    # ← don't join yourself
			thread.join(timeout=5)
			if thread.is_alive():
				# expected when the reader is blocked in a stalled socket read — it exits on its
				# own within the read timeout and cannot interfere with the replacement listener
				self.indiLOG.log(20, f"old listener thread {hubNumber} still draining, will exit on its own")
		del self.listenThread[hubNumber] 
		self.indiLOG.log(20,f"api v2 event Listener {hubNumber} stopped.")
		return 


	######################
	########################################
	def _newEventStreamSession(self):
		"""Create a fresh requests.Session for the SSE stream, with TCP keepalive on the socket.
		Never reuse a Session after a stream failure (#3): a poisoned pooled TLS/TCP connection can stop
		subsequent reconnects from establishing a usable stream. The keepalive lets the OS detect a
		genuinely dead peer, so a quiet-but-healthy stream is never mistaken for a failure."""
		session = requests.Session()
		try:
			sockOpts = [(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
						(socket.SOL_SOCKET,  socket.SO_KEEPALIVE, 1)]
			# idle before probes ≈ restart threshold (idle + 2x10s), floor 5s
			kaIdle = max(5, int(self.NumberOfSecondsEventRestart) - 20)
			for optName, optVal in (("TCP_KEEPALIVE", kaIdle), ("TCP_KEEPIDLE", kaIdle), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 2)):	# TCP_KEEPALIVE = macOS name for keepidle
				if hasattr(socket, optName): sockOpts.append((socket.IPPROTO_TCP, getattr(socket, optName), optVal))
			class _KeepaliveAdapter(requests.adapters.HTTPAdapter):
				def init_poolmanager(self, *args, **kwargs):
					kwargs['socket_options'] = sockOpts
					return super().init_poolmanager(*args, **kwargs)
			session.mount("https://", _KeepaliveAdapter())
		except Exception:
			self.indiLOG.log(30,"could not enable TCP keepalive on event stream, continuing without", exc_info=True)
		return session

	def listenToEvents(self, hubNumber, stopEvent):
		"""
		Connect to the Hue V2 HueEvL event stream and continuously process incoming events.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    stopEvent (threading.Event): set this event to signal the listener to stop

		Returns:
		    None
		"""

		if not self.hubIsEnabled[hubNumber]: return
		tStart = time.time()
		nSeconds = 100.
		debug = False
		nextId = -1
		nWrites = 0
		firstEvent = 0
		countingReplay = False		# True right after a gap-reconnect, while draining the bridge's replayed backlog
		replayCount = 0
		gapReplayWall = 0.
		resumeEpoch = 0
		firstIdAfter = None			# first ev-id received after a reconnect (to compare with the last ev-id before)
		reconnectFailures = 0		# consecutive failed (re)connects; reset when events flow. Drives the backoff delay.
		reconnectEntry = None		# the current reconnect's history record, so its 'skipped' count can be filled once known
		disconnectTime = None		# wall-clock when the current outage began; set on failure, cleared on reconnect (#4)
		if hubNumber not in self.bytesSend:
				self.bytesSend[hubNumber] = copy.deepcopy(_emptyBytesSend)
				#self.indiLOG.log(20,"listenToEvents ! bytesSend: {} -> {}".format(hubNumber, self.bytesSend[hubNumber]) )

		try:
			if not self.hubIsEnabled[hubNumber]: return
			if hubNumber not in self.hostIds:
				self.hostIds[hubNumber] = ""
				self.indiLOG.log(20,"Connecting to events from  hubNumber:{} not setup:  hostIds:{}".format(hubNumber, self.hostIds))
				return

			headers = { "hue-application-key": self.hostIds[hubNumber], "Accept": "text/event-stream" }
			EVENT_STREAM_URL = "https://{}/eventstream/clip/v2".format(self.ipAddresses[hubNumber])
			
			self.indiLOG.log(20,"Connecting to Hue EventStream hubNumber:{} .. at {}, writing events to:{}, ".format(hubNumber, EVENT_STREAM_URL,  self.listenThread[hubNumber]['fileName']))

			# A fresh keepalive-enabled Session for every (re)connect (built in _newEventStreamSession):
			# the OS detects a genuinely dead peer, and a poisoned pooled connection is never reused (#3).
			session = self._newEventStreamSession()

			self.listenThread[hubNumber]['lastMessage']  = time.time()
			while not stopEvent.is_set():
				response = None
				# If we have a stored event id, this is a reconnect (not the first-ever connect) → a gap
				# happened. Ask the bridge to replay buffered events via Last-Event-ID, and remember that
				# we must reconcile device states from a full bridge re-read once we're back.
				resumeId = self._lastEventId.get(hubNumber)
				if resumeId:
					headers["Last-Event-ID"] = resumeId
				else:
					headers.pop("Last-Event-ID", None)
				try:
					response = session.get(
						EVENT_STREAM_URL,
						headers=headers,
						stream=True,
						verify=False,
						# read timeout sits above both restart thresholds (+60s) so a reader abandoned by
						# stop_listener wakes up and exits soon after, instead of after 11 minutes
						timeout=(10, min(self.NumberOfSecondsEventTimeOut, max(self.NumberOfSecondsEventRestart, self.NumberOfSecondsEventWoMessage) + 60))
					)
					self.listenThread[hubNumber]['response'] = response

					#if time.time() - tStart > nSeconds: return
					#self.indiLOG.log(20," running: {}, sec since start:{:9.1f}".format(hubNumber, time.time() - tStart))

					if self.listenThread[hubNumber]['status'] != "run":
						self.listenerCleanup(hubNumber)
						return

					if response.status_code == 200:
						# first-ever connect always logged; routine reconnects only when EventApi debug is on
						if resumeId:
							if self.decideMyLog("EventApi"): self.indiLOG.log(10,"Successful Connected (reconnect): Bridge {} at {}".format(hubNumber, EVENT_STREAM_URL))
						else:
							self.indiLOG.log(20,"Successful Connected: Listening for events on Bridge: {} at:{}".format(hubNumber, EVENT_STREAM_URL))
						# true outage duration = time since the connection actually dropped (disconnectTime),
						# NOT since the last Hue event — a quiet-but-healthy bridge can be event-less for hours (#4)
						gapDur = (time.time() - disconnectTime) if disconnectTime else 0.
						disconnectTime = None
						if resumeId:
							# We missed the eventstream for a while. Count how many events the bridge
							# replays from the gap (ev-id = <epoch>:<idx>, so an id whose epoch predates the
							# reconnect is a backfilled/skipped event). The full bridge re-read is deferred
							# and only forced if the bridge does NOT replay (see the resolution below) —
							# when it replays, processing the replayed events already makes states current.
							if self.decideMyLog("EventApi"): self.indiLOG.log(10,"reconnect after {:.0f}s gap on bridge {} (last ev-id {}) — checking bridge replay".format(gapDur, hubNumber, resumeId))
							countingReplay = True
							replayCount = 0
							gapReplayWall = time.time()
							firstIdAfter = None		# will be set to the first ev-id received after this reconnect
							try:	resumeEpoch = int(str(resumeId).split(':')[0])	# lower bound for backfill detection
							except Exception:	resumeEpoch = 0
							# record this reconnect in the rolling history (last 100), shown in print-stats
							reconnectEntry = {"ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "hub": hubNumber, "gap": int(gapDur + 0.5), "skipped": None, "lastId": resumeId, "firstId": None}
							self._reconnectLog.append(reconnectEntry)
							if len(self._reconnectLog) > 100: del self._reconnectLog[0:len(self._reconnectLog) - 100]
		
						for line in response.iter_lines(decode_unicode=True):
							if hubNumber not in self.listenThread:
								# already stopped and removed — do NOT queue another stop_listener,
								# it would tear down the replacement listener the watchdog started
								self.indiLOG.log(20,f"stopping event logging Bridge {hubNumber}  was removed from listening")
								return
							if self.listenThread[hubNumber]['status'] != "run":
								# stop_listener is already handling this entry — just exit
								self.indiLOG.log(20,f"status = {self.listenThread[hubNumber]['status']}")
								return
							if not self.hubIsEnabled[hubNumber]:
								self.indiLOG.log(20,f"Bridge is disabled")
								self.delayedActionThread['actions'].put({"executionTime":time.time()+0.5, "stopListener": hubNumber})
								return
							if stopEvent.is_set():
								return	


							dt = int( time.time() - self.listenThread[hubNumber]['lastMessage'] +0.5)
							self.listenThread[hubNumber]['lastMessage']  = time.time()

							if hubNumber not in self.bytesSend: 
								self.bytesSend[hubNumber] = copy.deepcopy(_emptyBytesSend)
								#self.indiLOG.log(20,"listenToEvents-2 ! bytesSend: {} -> {}".format(hubNumber, self.bytesSend[hubNumber]) )
								
							binTime = int(min( self.bytesSend[hubNumber]['eventFreqBins']-1 , max(0, dt // self.bytesSend[hubNumber]['eventFreqBinWidth'])))
							self.bytesSend[hubNumber]['eventFreq'][binTime] += 1
							binTime5 = int(min( self.bytesSend[hubNumber]['eventFreqBins5']-1 , max(0, dt // self.bytesSend[hubNumber]['eventFreqBinWidth5'])))
							self.bytesSend[hubNumber]['eventFreq5'][binTime5] += 1
							
							if line:
								if reconnectFailures: reconnectFailures = 0	# data is flowing → connection is healthy, clear the backoff
								#if self.decideMyLog("EventApi") and firstEvent == 0:  self.indiLOG.log(20,"Connected! Listening for events  in line for hub Number: {}".format(hubNumber))
								if line.startswith('id: '):
									nextId = line.strip().split()[1]
									self._lastEventId[hubNumber] = nextId	# persist for Last-Event-ID resume / gap detection across restarts
									if countingReplay:
										if firstIdAfter is None:	# first ev-id received after the reconnect
											firstIdAfter = nextId
											if reconnectEntry is not None: reconnectEntry['firstId'] = nextId
										try:	evTs = int(str(nextId).split(':')[0])
										except Exception:	evTs = 0
										# a backfilled event lies between our last-seen id and the reconnect moment;
										# the resumeEpoch lower bound guards against a bridge clock/id reset going
										# backward (which would otherwise make every live event look "skipped")
										if evTs and resumeEpoch <= evTs < gapReplayWall - 2:
											replayCount += 1	# a backfilled event from during the gap
										else:
											countingReplay = False	# caught up to live events
											if reconnectEntry is not None: reconnectEntry['skipped'] = replayCount
											missed = gapDur > kEventReplayWindowSecs   # gap outlasted the replay buffer -> real outage, events may be lost
											if missed:
												# real outage: events during the gap may be unrecoverable -> force a full bridge re-read to reconcile states
												self.indiLOG.log(20,"bridge {}: gap of {:.0f}s EXCEEDED the ~{}s replay window — {} events replayed, but events during the gap MAY HAVE BEEN MISSED (last {} -> first {}); forcing full re-read".format(hubNumber, gapDur, kEventReplayWindowSecs, replayCount, resumeId, firstIdAfter))
												self.lastTimeFor['getHueConfig'] = 0
												self.lastTimeHTTPGet[hubNumber]['all'] = 0
												self.lastTimeHTTPGet[hubNumber]['v2'] = 0
												self.lastTimeFor['checkMissing'] = 0
											elif replayCount > 0:
												# replay covered the whole gap -> states current, no re-read
												if self.decideMyLog("EventApi"): self.indiLOG.log(10,"bridge {}: real gap of {:.0f}s — recovered {} events replayed by bridge (last {} -> first {}), states current, no re-read".format(hubNumber, gapDur, replayCount, resumeId, firstIdAfter))
											else:
												# short gap, no events occurred -> nothing missed, no re-read needed
												if self.decideMyLog("EventApi"): self.indiLOG.log(10,"bridge {}: no events during the {:.0f}s gap (nothing missed; last {} -> first {})".format(hubNumber, gapDur, resumeId, firstIdAfter))
									self.bytesSend[hubNumber]['events']['id'] += 1
									self.bytesSend[hubNumber]['events']['idL'] += len(str(line))
		
								elif line.startswith('data: '):
									data_str = line[5:].strip()
		
									try:
										events = json.loads(data_str)
										if firstEvent < 1:
											self.indiLOG.log(20,"first event from Bridge#:{}, ev-id:{}, event:{}".format(hubNumber, nextId, events))
											firstEvent +=1
		
										# write received events to hueEvents.json when EITHER the EventApi debug area OR
										# the WriteData debug area is on (WriteData also dumps allV1Data/allV2Data to json)
										if (self.decideMyLog("EventApi") or self.decideMyLog("WriteData")) and self.listenThread[hubNumber]['fileName'] != "":
											nWrites += 1
											if nWrites > 100: # store the last 100 events only
												mode = "w"
												nWrites = 0
											else:
												mode = "a"
											with open(self.listenThread[hubNumber]['fileName'], mode) as f:
												f.write("{}\n".format(json.dumps(events, indent=2)))
		
										self.bytesSend[hubNumber]['events']['data'] += 1
										self.bytesSend[hubNumber]['events']['dataL'] += len(str(data_str))
		
										self.digestV2Event(hubNumber, nextId, events)
									except json.JSONDecodeError:
										self.indiLOG.log(20,"Connected! Listening json error  hub Number:{}, data received:<{}<".format(hubNumber, data_str))
								else:
										pass
										#if debug:self.indiLOG.log(20,"event from:{}, decoded_line:>{}<".format(hubNumber, decoded_line))
				except requests.Timeout:
					if stopEvent.is_set():
						return
					if disconnectTime is None: disconnectTime = time.time()	# outage begins now (#4)
					reconnectFailures += 1
					delay = (0, 0, 2, 5, 10)[min(reconnectFailures, 4)]	# working conn dropped -> reconnect now; back off only if it keeps failing
					if delay: self.indiLOG.log(20,"Bridge read timeout (retry {}). Reconnecting in {}s...".format(reconnectFailures, delay))
					elif self.decideMyLog("EventApi"): self.indiLOG.log(10,"Bridge read timeout. Reconnecting now...")
					try: session.close()
					except Exception: pass
					session = self._newEventStreamSession()	# never reuse a Session after a failure (#3)
					if delay: time.sleep(delay)

				except requests.ConnectionError:
					if stopEvent.is_set():
						return
					if disconnectTime is None: disconnectTime = time.time()	# outage begins now (#4)
					reconnectFailures += 1
					delay = (0, 0, 2, 5, 10)[min(reconnectFailures, 4)]	# a graceful close (bridge recycling the SSE conn) drops us here → reconnect immediately
					if delay: self.indiLOG.log(20,"Bridge connection closed/unreachable (retry {}). Reconnecting in {}s...".format(reconnectFailures, delay))
					elif self.decideMyLog("EventApi"): self.indiLOG.log(10,"Bridge connection closed/unreachable. Reconnecting now...")
					try: session.close()
					except Exception: pass
					session = self._newEventStreamSession()	# never reuse a Session after a failure (#3)
					if delay: time.sleep(delay)

				except Exception as e:
					if stopEvent.is_set():
						return
					if disconnectTime is None: disconnectTime = time.time()	# outage begins now (#4)
					reconnectFailures += 1
					delay = (0, 0, 2, 5, 10)[min(reconnectFailures, 4)]
					self.indiLOG.log(20,f"Error: {e}. Reconnecting in {delay}s...")
					try: session.close()
					except Exception: pass
					session = self._newEventStreamSession()	# never reuse a Session after a failure (#3)
					if delay: time.sleep(delay)
				finally:
					# only clear our own response — a replaced (zombie) reader must not
					# null out the entry now owned by the watchdog's new listener thread
					if hubNumber in self.listenThread and self.listenThread[hubNumber].get('response') is response:
						self.listenThread[hubNumber]['response'] = None
					if disconnectTime is None: disconnectTime = time.time()	# stream ended without an exception (#4)

				if hubNumber not in self.listenThread:	# cleaned up while we slept — exit quietly
					return
				if self.listenThread[hubNumber].get('stop_event') is not stopEvent:	# entry belongs to a newer listener
					return
				self.listenThread[hubNumber]['lastMessage']  = time.time()

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)




	def _motionHealthFlapHint(self, areaName):
		"""Record a MotionAware health-change event for this area and, once it has flapped more than 3 times
		in the last hour, return an advisory string to append to the warning (else ""). Keeps the per-area
		timestamp list pruned to the rolling 1-hour window."""
		try:
			now = time.time()
			ev = self._motionHealthEvents.setdefault(areaName, [])
			ev.append(now)
			cutoff = now - 3600
			while ev and ev[0] < cutoff:
				del ev[0]
			if len(ev) > 3:
				return "   >>> !!! power cycle hue lamps/switches, check for bad RF interference !!! <<<"
		except Exception:
			pass
		return ""

	######################
	########################################
	def digestV2Event(self, hubNumber, nextId, events):
		"""
		Process V2 HueEvL event data and dispatch state updates to matching Indigo devices.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    nextId (int): the incrementing HueEvL event sequence number
		    events (list): list of parsed Hue HueEvL event dictionaries

		Returns:
		    None
		"""
		try:
			
			services = self.allV2Data[hubNumber]['services']
			self.deviceUpdateList  = dict()	# local — one listener thread runs per bridge; an instance attribute would be raced

			for hueEvent in events:
				evDateString = hueEvent.get("creationtime",datetime.datetime.now().strftime(_defaultDateStampFormat))
				dt = datetime.datetime.fromisoformat(evDateString)
				sinceEpoch = dt.timestamp()
				evType = hueEvent.get("type","empty")
				evData = hueEvent.get("data",list())
				if self.decideMyLog("EventApi"): self.indiLOG.log(self.sendDeviceUpdatesTo,"digestV2Event evType {}  eventDict:{:},".format(evType,  evData))

				if evType == "update":
					self.bytesSend[hubNumber]['events']['upd'] += 1
					self.bytesSend[hubNumber]['events']['updL'] += len(str(evData))
					stateUpdateList = list()
					for eventDict in hueEvent['data']:
						done = False
						doPrint = False
						if "xxxcontact_report" in eventDict: doPrint = True

						event = None
						found = False
						id1 = ""
						indigoDevice = None
						servicetype = eventDict['type']

						id_v1 = eventDict.get("id_v1",None)
						if id_v1 == "/groups/0": #Do not hande bridge group
							continue
							
						#doPrint = id_v1 in ["x/groups/89", "xx/lights/63"]
						try:	xx, vType, id1 = id_v1.split("/")
						except: xx, vType, id1 = "","", None

						serviceId = eventDict['id']

						if servicetype == "grouped_light_level":
							#if self.decideMyLog("EventApi"): self.indiLOG.log(20,"digestV2Event contact (0) eventDict:{:},".format( eventDict))
							vType = "grouped_light_level"
							
						if doPrint: self.indiLOG.log(20,"digestV2Event id {} servicetype:{},  evdict:{:},".format(str(id_v1), servicetype,  eventDict))

						# ignore some  types
						owner = eventDict.get('owner', None)
						if owner is not None:
							if owner.get("rtype"," ").find("bridge") >-1:
								continue
						if 	servicetype == "service_group":
							continue

						if servicetype == "device":
							#if self.decideMyLog("EventApi"): self.indiLOG.log(20,"digestV2Event device (0) eventDict:{:},".format( eventDict))
							vType = "device"
							

						resourceType, ownerId, rtype, info, indigoIdOwner, indigoDevice  = self.getDictInfoV2FromOwner(hubNumber,  owner)

						indigoIdFromV2 = self.serviceidToIndigoId[hubNumber].get(serviceId, None)
		

						indigoIdDev = None
						if id_v1 is not None:
							indigoIdDev = self._id_v1Index.get(hubNumber, {}).get(id_v1)

						indigoId 					  													 = indigoIdFromV2
						if indigoId is None and indigoIdOwner  in self.deviceCopiesFromIndigo : indigoId = indigoIdOwner
						if indigoId is None and indigoIdDev    in self.deviceCopiesFromIndigo : indigoId = indigoIdDev

						if indigoId is None: # no info at all
							#if self.decideMyLog("EventApi"): self.indiLOG.log(10,"digestV2Event  no devId for: {:},".format(eventDict))
							"""
							fix me:
no devId for:
			{'id': 'e3a0a2fc-f89b-4f9a-8029-65116badfe01', 'light': {'light_level_report': {'changed': '2026-02-10T17:51:00.651Z', 'light_level': 2272}}, 'owner': {'rid': 'ddf88d2b-68ba-4fef-91c2-d6c8028a1b4c', 'rtype': 'service_group'}, 'type': 'grouped_light_level'},
			{'id': '195d65be-050b-40f9-9906-645cc846fcd4', 'id_v1': '/scenes/m9ok6dO2H4QpxmV3', 'status': {'active': 'inactive'}, 'type': 'scene'},
			{'id': '11fc112c-665d-419e-ba86-af07edb690e2', 'id_v1': '/scenes/9darf0DPcaFIC8iM', 'status': {'active': 'static', 'last_recall': '2026-02-10T17:30:40.130Z'}, 'type': 'scene'},

							"""
							continue

						indigoDevice = self.deviceCopiesFromIndigo[indigoId]
						logChanges =  (self.pluginPrefs['logAnyChanges'] == "yes")   or   self.trackSpecificDevice == indigoDevice.id   or   (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and indigoDevice.pluginProps.get('logChanges', True))
						if self.trackSpecificDevice == indigoDevice.id:	sendLog = 20
						else: 										    sendLog = self.sendDeviceUpdatesTo
						doPrint = doPrint or logChanges
						if doPrint: self.indiLOG.log(sendLog,"digestV2Event accepted dev: {:12}  {:40}  --  {:},".format(indigoId, indigoDevice.name, eventDict))


						if servicetype in ['contact','tamper','convenience_area_motion','motion_area_configuration','grouped_motion']:
							if owner is None:
								stateUpdateList = self.printErrorMotionEvent(hubNumber, eventDict, stateUpdateList)
								continue

							if servicetype == "contact":
								if doPrint or  self.decideMyLog("EventApi"): self.indiLOG.log(sendLog,"digestV2Event contact (0) indioId:{:}, eventDict:{:},".format(indigoId,  eventDict))
								if indigoDevice is not None:
									stateUpdateList = self.fillIndigoStatesWithApi2_contact_Events( servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, "contact", 0, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "tamper":
								#if self.decideMyLog("EventApi"): self.indiLOG.log(20,"digestV2Event tamper (0) indioId:{:}, eventDict:{:},".format(indigoId,  eventDict))
								if indigoDevice is not None:
									stateUpdateList = self.fillIndigoStatesWithApi2_tamper_Events( servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, "contact", 0, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "convenience_area_motion":
								#if self.decideMyLog("EventApi"): self.indiLOG.log(20,"digestV2Eventc convenience_area_motion  (0) eventDict:{},".format( eventDict))
								if indigoDevice is not None:
									vType = "convenience_area_motion"
									stateUpdateList = self.fillIndigoStatesWithApi2_motion_area(	servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, "convenience_area_motion", 0, evType, serviceId,  stateUpdateList)
									done = True

							elif servicetype == "motion_area_configuration":
								#if self.decideMyLog("EventApi"): self.indiLOG.log(20,"digestV2Event motion_area_configuration (0) eventDict:{},".format( eventDict))
								if indigoDevice is not None:
									stateUpdateList = self.fillIndigoStatesWithApi2_motion_area(	servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, "motion_area_configuration", 0, evType, serviceId,  stateUpdateList)
									done = True


							elif servicetype == "grouped_motion":
									indigoId   = self.getServiceDictItem(hubNumber, "grouped_motion", serviceId, "indigoId")
									if indigoId in self.deviceCopiesFromIndigo:
										indigoDevice = self.deviceCopiesFromIndigo[indigoId]
										stateUpdateList = self.fillIndigoStatesWithApi2_motion_area(	servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, "grouped_motion", 0, evType, serviceId,  stateUpdateList)
										done = True

						elif vType == "" and not done:
							self.fillIndigoStatesWithApi2_other_Events0(	servicetype, hubNumber, eventDict,  serviceId)


						#this is v1 stuff:#############################################
						elif vType not in [""] and not done:
							# Prefer the service-id -> device map, but fall back to the indigoId already resolved
							# from owner/id_v1 above. A zone's grouped_light id is often missing from
							# serviceidToIndigoId while its owner (the zone) still resolves to the Indigo group
							# device; without this fallback the zone's grouped_light events were dropped (rooms
							# worked because their grouped_light id happened to be in the map).
							indigoIdBySvc = self.serviceidToIndigoId[hubNumber].get(serviceId, None)
							if indigoIdBySvc is not None:
								indigoId = indigoIdBySvc

							if indigoId is not None and indigoId in self.deviceCopiesFromIndigo:
								indigoDevice = self.deviceCopiesFromIndigo[indigoId]
							else:
								if self.decideMyLog("EventApi"): self.indiLOG.log(10,"digestV2Event (6) REJECT indigoId:{} does not give valid device, digestV2Event:{}".format(  indigoId, eventDict), exc_info=True)
								continue

							if servicetype in _notAccptedEventTypes:
								done = True
								if self.decideMyLog("EventApi"): self.indiLOG.log(10,"digestV2Event (7) REJECT not accepted type; event from hub#:{}, evType:{}, id_v1:{},".format(hubNumber, servicetype, id_v1))
								continue

							if servicetype != "device" and servicetype not in services:
								if self.decideMyLog("EventApi"): self.indiLOG.log(10,"digestV2Event (8) REJECT not found event from hub#:{}, evType:{}, id_v1:{} ignored, srviceType:{} ,".format(hubNumber, servicetype, id_v1, servicetype))
								continue

							if servicetype == "device":
								stateUpdateList = self.fillIndigoStatesWithApi2_device_Events(					servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "light":
								stateUpdateList = self.fillIndigoStatesWithApi2_light_Events(					servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList, doPrint=doPrint)
								done = True

							elif servicetype == "light_level":
								self.fillIndigoStatesWithApi2_light_level_Events( 								servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "grouped_light_level":
								self.fillIndigoStatesWithApi2_grouped_light_level_Events( 						servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "motion":
								stateUpdateList = self.fillIndigoStatesWithApi2_motion_Events(					servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "temperature":
								stateUpdateList = self.fillIndigoStatesWithApi2_temperature_Events(				servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "button":
								stateUpdateList = self.fillIndigoStatesWithApi2_button_Events(					servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "relative_rotary":
								stateUpdateList = self.fillIndigoStatesWithApi2_relative_rotary_Events(			servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "grouped_light":
								stateUpdateList = self.fillIndigoStatesWithApi2_grouped_light_Events(			servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "sensor":
								self.fillIndigoStatesWithApi2_Sensor_Events( 									servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "bridge":
								stateUpdateList = self.fillIndigoStatesWithApi2_bridge_Events(					servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "device_software_update":
								stateUpdateList = self.fillIndigoStatesWithApi2_device_software_update_Events(	servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "zigbee_connectivity":
								stateUpdateList = self.fillIndigoStatesWithApi2_zigbee_connectivity_Events(	servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList, doPrint=doPrint)
								done = True

							elif servicetype == "zgp_connectivity":
								stateUpdateList = self.fillIndigoStatesWithApi2_zgp_connectivity(	servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "zigbee_device_discovery":
								stateUpdateList = self.fillIndigoStatesWithApi2_zigbee_device_discovery_Events(servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							elif servicetype == "device_power":
								stateUpdateList = self.fillIndigoStatesWithApi2_device_power( 					servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True

							else:
								stateUpdateList = self.fillIndigoStatesWithApi2_other_Events(					servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
								done = True


						if stateUpdateList != list() and done:
							if indigoId not in self.deviceUpdateList : self.deviceUpdateList [indigoId] = list()
							self.deviceUpdateList [indigoId] += stateUpdateList
							stateUpdateList = list()
						else:
							pass
							#if self.decideMyLog("EventApi"): self.indiLOG.log(10,"digestV2Event (10)  stateUpdateList: is empty ")

				else:
					self.bytesSend[hubNumber]['events']['other'] += 1
					self.bytesSend[hubNumber]['events']['otherL'] += len(str(evData))

					if evType in ['add','delete']:
						self.indiLOG.log(10,"digestV2Event  received >>{}<<  message  eventData:{}".format(evType, evData))
						self.lastTimeFor['getHueConfig'] = 0
						self.lastTimeHTTPGet[hubNumber]['all'] = 0
						self.lastTimeHTTPGet[hubNumber]['v2'] = 0
						self.lastTimeFor['checkMissing'] = 0
					elif evType == "error":
						self.indiLOG.log(30,"digestV2Event  received >>{}<<  message  eventData:{}".format(evType,  evData))

			if self.deviceUpdateList  != dict():
				for devId in self.deviceUpdateList:
					if devId is None:
						self.indiLOG.log(20,"digestV2Event devId is None  self.deviceUpdateList :{}".format(self.deviceUpdateList ))
						continue
						
					if devId not in self.deviceCopiesFromIndigo:
						device = indigo.devices[devId]
						self.deviceCopiesFromIndigo[devId] = device
						
					device = self.deviceCopiesFromIndigo[devId]
					logChanges =  (self.pluginPrefs['logAnyChanges'] == "yes")   or   self.trackSpecificDevice == device.id   or   (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and device.pluginProps.get('logChanges', True))
					if self.trackSpecificDevice == device.id:	sendLog = 20
					else: 									    sendLog = self.sendDeviceUpdatesTo
					if logChanges: self.indiLOG.log(sendLog,"digestV2Event devId: {} self.deviceUpdateList :{}".format(devId, self.deviceUpdateList ))
					self.updateDeviceState(device, self.deviceUpdateList[devId], calledFrom="digestV2Event")
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return

	# printErrorMotionEvent
	########################################
	def	printErrorMotionEvent(self, hubNumber, eventDict, stateUpdateList):
		"""
		Log and process health and participant error events for motion area devices.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			printGeneral = True
			servicetype = eventDict['type']
			serviceId = eventDict['id']
			if servicetype == "motion_area_configuration":
				inId  = self.serviceidToIndigoId[hubNumber].get(serviceId, None)
				if self.deviceCopiesFromIndigo.get(inId,None) is not None:
					motionDevice = self.deviceCopiesFromIndigo[inId]
					motionDeviceName = self.deviceCopiesFromIndigo[inId].name
				else:
					motionDevice = None
					motionDeviceName = None
				"""
				looking at:
					{'id': '209bdb4a-e77e-465e-8174-77b427318c4a',
					'participants': [
							{'resource': {'rid': 'a545bfe9-5863-4d74-84ae-b64a2c80bbfa', 'rtype': 'motion_area_candidate'}, 'status': {'health': 'healthy'}},
							{'resource': {'rid': '339e6812-c25e-4d5c-825d-f3a74aaa8a40', 'rtype': 'motion_area_candidate'}, 'status': {'health': 'unhealthy'}}, <---  looking for
							...
					'type': 'motion_area_configuration'},
				and
   					{'health': 'recovering', 'id': '209bdb4a-e77e-465e-8174-77b427318c4a', 'type': 'motion_area_configuration'},
   					{'health': 'healthy', 'id': '209bdb4a-e77e-465e-8174-77b427318c4a', 'type': 'motion_area_configuration'},
				"""
				if "health" in eventDict:
					health = eventDict['health']
					if motionDevice is not None:
						self.doErrorLog("Hue motion area{:40} \"health\" has changed to  \"{:}\" {}".format(motionDeviceName, health, self._motionHealthFlapHint(motionDeviceName)), level=30, key="motionAreaHealth-"+str(motionDeviceName))
						printGeneral = False
						# write directly — motionDevice is not the device the caller's stateUpdateList belongs to
						self.checkIfUpdateState(motionDevice, 'health', 	health)

				if "participants" in eventDict:
					for participant in eventDict.get('participants', dict()):
						#self.indiLOG.log(30,"event from hue participant{:}".format( participant))
						info = participant.get('status',"")
						if "resource" in  participant:
							resource  = participant.get('resource', dict())
							rid = resource.get('rid',"")
							if "health" in info:
								status = info.get('health',' unknown')
								inId  = self.serviceidToIndigoId[hubNumber].get(rid, None)
								if inId is not None:
									device = self.deviceCopiesFromIndigo[inId]
									self.doErrorLog("Hue device {:40}  in motion area {:40}  status has changed to  \"{:}\"  {}".format(device.name, motionDeviceName, status, self._motionHealthFlapHint(motionDeviceName)), level=30, key="motionPartHealth-"+str(device.name)+"-"+str(motionDeviceName))
									printGeneral = False

				if printGeneral:
					self.indiLOG.log(30,"event from hue participants general message \n{:},".format( eventDict))
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_device_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		  {	"id": "8063201f-1544-44e9-a18e-45cbe22ba766",
			"metadata": {   "name": "Contact sensor -1"	},
			"type": "device"  }

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			if "metadata"  not in eventDict:											return stateUpdateList
			if "name"  not in eventDict['metadata']:									return stateUpdateList
			stateUpdateList 	= self.checkIfUpdateState(indigoDevice, 'nameOnBridge', 	eventDict['metadata']['name'], 			stateUpdateList=stateUpdateList )
			#self.indiLOG.log(20,"exit :  _device_Events    pass name:{}; stateUpdateList:{}".format(eventDict['metadata']['name'], stateUpdateList))
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_zigbee_device_discovery_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList, doPrint=False):
		"""
		{'id': '1143e54c-17d9-49aa-be57-2ad6ffd21b81',  point to zigbee discovery
		'owner': {'rid': '4af49c06-a5f9-4068-bc78-7f29180721c8', 'rtype': 'device'},  points to bridge
		'status': 'ready', 'type': 'zigbee_device_discovery'}, dont know what to do with it

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update
		    doPrint (bool, default False): if True, log the HTTP request/response details

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			if "status"  not in eventDict:		
				return stateUpdateList
			stateUpdateList 	= self.checkIfUpdateState(indigoDevice, 'status', 	eventDict['status'], 			stateUpdateList=stateUpdateList )
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList



	######################
	########################################
	def fillIndigoStatesWithApi2_device_power(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		   {'id': 'fbb37dd0-ca2b-4ba4-9d4f-34d123976637',
			'id_v1': '/sensors/190',
			'owner': {'rid': '527e82ef-9e7a-4c6f-8cbb-4f8a908c62fb', 'rtype': 'device'},
			'power_state': {'battery_level': 64, 'battery_state': 'normal'},
			'type': 'device_power'}

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			if "power_state"  not in eventDict:											return stateUpdateList
			power_state = eventDict['power_state']
			batteryLevel = power_state.get("battery_level","")
			stateUpdateList 	= self.checkIfUpdateState(indigoDevice, 'batteryLevel', 	batteryLevel, 			stateUpdateList=stateUpdateList )
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_motion_area(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
	      { motion areas
        "id": "ff7e00ab-f4b4-4743-a27d-d85906dc3703",<-- event id
        "motion": {    "motion": false,   "motion_report": {    "changed": "2026-01-16T09:04:27.055Z",  "motion": false  },  "motion_valid": true    },
        "sensitivity": {"sensitivity": 3},
        "enabled": false,
        "health": "not_running",
        "owner": {  "rid": "209bdb4a-e77e-465e-8174-77b427318c4a", "rtype": "motion_area_configuration"  }, <-- link to dict
        "type": "convenience_area_motion"
     	 }
     	{
		# for grouped motions
      {
        "id": "e77c8c64-3c45-41eb-9ae7-c2970e311118", <-- event id
        "motion": {          "motion_report": {            "changed": "2026-01-23T21:54:33.426Z",            "motion": false          }        },
        "owner": {            "rid": "ddf88d2b-68ba-4fef-91c2-d6c8028a1b4c", <-- trigger Id to link to dict           "rtype": "service_group"        },
        "type": "grouped_motion"
      }

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
 		"""
		try:
			if self.decideMyLog("EventApi") and vType == "grouped_motion":self.indiLOG.log(self.sendDeviceUpdatesTo,"into:{:20}, type:{}, eventDict:{}".format(servicetype, vType, eventDict))
			if "motion"  in eventDict and "motion"	in eventDict['motion']:
				motion = eventDict['motion']
				if motion is None:
					on = False
					motionValid = False
				else:
					on = motion['motion']
					motionValid = motion['motion_valid']
				if on:
						stateUpdateList = self.incrementEventNumber( indigoDevice,  stateUpdateList)
						sensorIcon = indigo.kStateImageSel.MotionSensorTripped
				else:	sensorIcon = indigo.kStateImageSel.MotionSensor
				stateUpdateList				= self.checkIfUpdateState(indigoDevice, 'onOffState', 	on,  uiImage=sensorIcon , 					stateUpdateList=stateUpdateList)
				stateUpdateList				= self.checkIfUpdateState(indigoDevice, 'motionValid', 	motionValid,			stateUpdateList=stateUpdateList )

			# for grouped motions
			if vType ==  "grouped_motion":
				if "motion"  in eventDict and "motion_report" in eventDict['motion']:
					motion = eventDict['motion']['motion_report']
					if motion is None:
						on = False
						sensorIcon = indigo.kStateImageSel.MotionSensor
					else:
						on = motion['motion']
					if on:
						stateUpdateList = self.incrementEventNumber( indigoDevice,  stateUpdateList)
						sensorIcon = indigo.kStateImageSel.MotionSensorTripped
					else:				sensorIcon = indigo.kStateImageSel.MotionSensor
					#if self.decideMyLog("EventApi"): self.indiLOG.log(10,"\ngrouped motions..  motion:{}\n".format(eventDict['motion']))
					stateUpdateList				= self.checkIfUpdateState(indigoDevice, 'onOffState', 	on, uiImage=sensorIcon , 					stateUpdateList=stateUpdateList)
					#stateUpdateList				= self.checkIfUpdateState(indigoDevice, 'onOffState', 	on, uiValue="on" if on else "off", uiImage=sensorIcon , 					stateUpdateList=stateUpdateList)

			if "sensitivity"  in eventDict and "sensitivity" in indigoDevice.states:
					sensiivity = eventDict['sensitivity']['sensitivity']
					stateUpdateList 		= self.checkIfUpdateState(indigoDevice, 'sensitivity', 	sensiivity,				stateUpdateList=stateUpdateList )
			if "enabled"  in eventDict and "enabled" in indigoDevice.states:
					stateUpdateList 		= self.checkIfUpdateState(indigoDevice, 'enabled', 		eventDict['enabled'],	stateUpdateList=stateUpdateList )
			if "health"  in eventDict and "health" in indigoDevice.states:
					stateUpdateList 		= self.checkIfUpdateState(indigoDevice, 'health', 		eventDict['health'],	stateUpdateList=stateUpdateList )

			lastUpdated = datetime.datetime.now().strftime(_defaultDateStampFormat)
			stateUpdateList 			= self.checkIfUpdateState(indigoDevice, 'lastUpdated', 				lastUpdated, 				stateUpdateList=stateUpdateList )

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_other_Events0(self, servicetype, hubNumber, eventDict,  serviceId):
		"""
		Stub handler for unrecognized V2 event types; does nothing.

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    serviceId (str): the Hue service UUID string from the event

		Returns:
		    None
		"""

		try:
			pass
			#if self.decideMyLog("EventApi"): self.indiLOG.log(20,"fillIndigoStatesWithApi2_other_Events0  servicetype:{:20},  other events eventDict:{}".format(servicetype, eventDict))
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return


	######################
	########################################
	def fillIndigoStatesWithApi2_other_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		Log unrecognized V2 event types at the EventApi debug level.

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""

		try:
			pass
			if self.decideMyLog("EventApi"): self.indiLOG.log(self.sendDeviceUpdatesTo,"fillIndigoStatesWithApi2_other_Events    servicetype:{:20},  eventDict:{}".format(servicetype, eventDict))
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_grouped_light_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
        "dimming": { "brightness": 2.2920000000000003  },
        "id": "b7360175-6e76-45f2-81a2-9f3115e1d8a2",
        "id_v1": "/groups/3",
        "owner": { "rid": "69ec5afb-d615-40f0-9335-f93e6f83ea47",  "rtype": "room"  },
        "type": "grouped_light"

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			doPrint = False
			if doPrint: self.indiLOG.log(20,"Hue device {:40} grouped light:{}".format(indigoDevice.name, eventDict))
			stateUpdateList = self.doLightUpdate(hubNumber, indigoDevice, eventDict, stateUpdateList)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_zigbee_connectivity_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList, doPrint=False):
		"""
		{'id': '03dda917-4fd4-4eee-9a29-9e326c713c3e', 'id_v1': '/lights/35',
		'owner': {'rid': 'e84fc3ca-185f-47c4-bdf7-aaf69df10176', 'rtype': 'device'},
		'status': 'connectivity_issue', 'type': 'zigbee_connectivity'},

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update
		    doPrint (bool, default False): if True, log the HTTP request/response details

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			#if doPrint: self.indiLOG.log(30,"Hue device {:40} zigbee status ".format(indigoDevice.name, eventDict))
			stateUpdateList = self.updateOnline( indigoDevice, eventDict['status'] in ['connected'], stateUpdateList) 

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_zgp_connectivity(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		{'id': '03dda917-4fd4-4eee-9a29-9e326c713c3e', 'id_v1': '/sensors/35',
		'owner': {'rid': 'e84fc3ca-185f-47c4-bdf7-aaf69df10176', 'rtype': 'device'}, 
		'status': 'xxx', 'type': 'zgp_connectivity'}, # xxx = one of connected, disconnected, connectivity_issue, unidirectional_incoming, pending_discovery

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			stateUpdateList = self.updateOnline( indigoDevice, eventDict['status'] in ['connected', 'unidirectional_incoming'], stateUpdateList)
	
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def updateOnline(self,  indigoDevice, online,   stateUpdateList):
		"""
		Update the device online state and set or clear the error state on the Indigo server.

		Args:
		    indigoDevice (indigo.device): the Indigo device to update
		    online (bool): True if the device is online
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			if not online:
				self.indiLOG.log(30,"Hue device {:40} seems to have a connection problem ".format(indigoDevice.name))
				indigoDevice.setErrorStateOnServer("disconnected")
			if online :
				if not indigoDevice.states['online']:
					self.indiLOG.log(30,"Hue device {:40} is back online ".format(indigoDevice.name))
				indigoDevice.setErrorStateOnServer(None)
				
			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'online', 	online, 	stateUpdateList=stateUpdateList)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_device_software_update_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		Log device software update events at debug level.

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""

		try:
			if self.decideMyLog("EventApi"): self.indiLOG.log(10,"into:{:20}, eventDict:{}".format(servicetype, eventDict))
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_bridge_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		Log bridge events at debug level.

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""

		try:
			if self.decideMyLog("EventApi"): self.indiLOG.log(10,"into:{:20}, eventDict:{}".format(servicetype, eventDict))
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_Sensor_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		eventDict:{'id': 'cb5939d4-da9e-4b71-ab0b-33cef5100e82', 'id_v1': '/sensors/130', 'owner': {'rid': 'f59242d4-9fdb-419d-bf3a-c8b43656833f', 'rtype': 'device'},
		'power_state': {'battery_level': 83, 'battery_state': 'normal'}, 'type': 'sensor'}

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			if "power_state" not in eventDict: 											return stateUpdateList
			if "battery_level" not in eventDict['power_state']: 						return stateUpdateList
			battery_level = eventDict['power_state']['battery_level']
			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'batteryLevel', 	battery_level, 	stateUpdateList=stateUpdateList)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_relative_rotary_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
			{'id': '2ab760ec-74ac-4031-bf1e-b37e74243b3e', 'id_v1': '/sensors/77', 'owner': {'rid': '23f2b929-b61d-4aef-be5b-3c6cc5af7ddf', 'rtype': 'device'},
			'relative_rotary': {'last_event': {'action': 'start', 'rotation': {'direction': 'counter_clock_wise', 'duration': 400, 'steps': 75}},
				'rotary_report': {'action': 'start' / repeat , 'rotation': {'direction': 'counter_clock_wise'/ clock_wise, 'duration': 400, 'steps': 75}, 'updated': '2025-11-10T20:15:27.986Z'}}, 'type': 'relative_rotary'}

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
 		"""
		try:
			#if self.decideMyLog("EventApi"): self.indiLOG.log(10,"into:{:20}, eventDict:{}".format(servicetype, eventDict))
			if "rotary_report" not in eventDict[servicetype]: 							return stateUpdateList
			rotation = eventDict[servicetype]['rotary_report']['rotation']
			sign = 1 if rotation['direction'] == "clock_wise" else -1

			stateUpdateList = self.incrementEventNumber( indigoDevice,  stateUpdateList)

			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'rotaryEventID', 			str(nextId), 					stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'expectedEventDuration', 	rotation['duration'],		stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'expectedRotation', 		rotation['steps']*sign, 	stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'onOffState', 				True, uiImage=indigo.kStateImageSel.PowerOn , 						stateUpdateList=stateUpdateList)
			self.delayedActionThread['actions'].put({"executionTime":time.time()+2 , "devid":indigoDevice.id, "state":"onOffState", "value": False,  "uiValue":"", "uiImage":indigo.kStateImageSel.PowerOff})
	

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList



	######################
	########################################
	def fillIndigoStatesWithApi2_button_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		Delegate button press processing to fill_Button_Events.

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		return self.fill_Button_Events(servicetype, hubNumber, indigoDevice, eventDict,  serviceId, nextId, stateUpdateList)


	######################
	########################################
	def fill_Button_Events(self, servicetype, hubNumber, indigoDevice, eventDict,  serviceId, nextId, stateUpdateList):



		"""
2025-11-10 22:00:25 into:button              , eventDict:{'button': {'button_report': {'event': 'initial_press', 'updated': '2025-11-10T21:00:25.844Z'}, 'last_event': 'initial_press'},
										'id': '38fba031-fa86-477c-8334-d3cdddb40d5a', 'id_v1': '/sensors/78', 'owner': {'rid': '23f2b929-b61d-4aef-be5b-3c6cc5af7ddf', 'rtype': 'device'}, 'type': 'button'}

2025-11-10 22:00:26 into:button              , eventDict:{'button': {'button_report': {'event': 'short_release', 'updated': '2025-11-10T21:00:25.969Z'}, 'last_event': 'short_release'},
										'id': '38fba031-fa86-477c-8334-d3cdddb40d5a', 'id_v1': '/sensors/78', 'owner': {'rid': '23f2b929-b61d-4aef-be5b-3c6cc5af7ddf', 'rtype': 'device'}, 'type': 'button'}


08.02.2026 at 00:35:51
	{'button': {'button_report': {'event': 'initial_press', 'updated': '2026-02-07T23:35:51.796Z'}, 'last_event': 'initial_press'}, 'id': '3d23183f-baf2-4367-8aa2-dd92dd63cc9e', 'id_v1': '/sensors/152', 'owner': {'rid': '90cfe19e-0b21-4b51-bab7-34285b0a4dbd', 'rtype': 'device'}, 'type': 'button'}
	{'button': {'button_report': {'event': 'short_release', 'updated': '2026-02-07T23:35:51.983Z'}, 'last_event': 'short_release'}, 'id': '3d23183f-baf2-4367-8aa2-dd92dd63cc9e', 'id_v1': '/sensors/152', 'owner': {'rid': '90cfe19e-0b21-4b51-bab7-34285b0a4dbd', 'rtype': 'device'}, 'type': 'button'}

	{'button': {'button_report': {'event': 'initial_press', 'updated': '2026-02-07T23:35:56.392Z'}, 'last_event': 'initial_press'}, 'id': '709e75a3-2b42-4d8b-bbc9-846af6f0bcbb', 'id_v1': '/sensors/152', 'owner': {'rid': '90cfe19e-0b21-4b51-bab7-34285b0a4dbd', 'rtype': 'device'}, 'type': 'button'}
	{'button': {'button_report': {'event': 'short_release', 'updated': '2026-02-07T23:35:56.640Z'}, 'last_event': 'short_release'}, 'id': '709e75a3-2b42-4d8b-bbc9-846af6f0bcbb', 'id_v1': '/sensors/152', 'owner': {'rid': '90cfe19e-0b21-4b51-bab7-34285b0a4dbd', 'rtype': 'device'}, 'type': 'button'}

	{'button': {'button_report': {'event': 'initial_press', 'updated': '2026-02-07T23:35:57.743Z'}, 'last_event': 'initial_press'}, 'id': '3dc3a80c-b55a-476c-a30a-f6a5e06bdf5c', 'id_v1': '/sensors/152', 'owner': {'rid': '90cfe19e-0b21-4b51-bab7-34285b0a4dbd', 'rtype': 'device'}, 'type': 'button'}
	{'button': {'button_report': {'event': 'short_release', 'updated': '2026-02-07T23:35:57.992Z'}, 'last_event': 'short_release'}, 'id': '3dc3a80c-b55a-476c-a30a-f6a5e06bdf5c', 'id_v1': '/sensors/152', 'owner': {'rid': '90cfe19e-0b21-4b51-bab7-34285b0a4dbd', 'rtype': 'device'}, 'type': 'button'}

	{'button': {'button_report': {'event': 'initial_press', 'updated': '2026-02-07T23:35:59.323Z'}, 'last_event': 'initial_press'}, 'id': 'b6f6b6a6-06b7-4de8-9135-491f7feb26ab', 'id_v1': '/sensors/152', 'owner': {'rid': '90cfe19e-0b21-4b51-bab7-34285b0a4dbd', 'rtype': 'device'}, 'type': 'button'}
	{'button': {'button_report': {'event': 'short_release', 'updated': '2026-02-07T23:35:59.511Z'}, 'last_event': 'short_release'}, 'id': 'b6f6b6a6-06b7-4de8-9135-491f7feb26ab', 'id_v1': '/sensors/152', 'owner': {'rid': '90cfe19e-0b21-4b51-bab7-34285b0a4dbd', 'rtype': 'device'}, 'type': 'button'}


		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    serviceId (str): the Hue service UUID string from the event
		    nextId (int): the incrementing HueEvL event sequence number
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			# NOTE: do NOT gate on useApi2ForSensorEvents here. digestV2Event only runs for the v2 SSE
			# event stream, so API2 is already in use by the time we get here; this gate (which has no UI
			# control and defaults False, and is absent from the motion/temperature/contact siblings) only
			# ever silently dropped button presses on Pro bridges. Left disabled like the tamper sibling.
			#if not self.pluginPrefs.get("useApi2ForSensorEvents", False): return stateUpdateList
			#if self.decideMyLog("EventApi"): self.indiLOG.log(20,"into:{:20}, eventDict:{}".format(servicetype, eventDict))
			servicetype = "button"
			if "button_report" not in eventDict[servicetype]: 							return stateUpdateList
			if "services" not in self.allV2Data[hubNumber]: 							return stateUpdateList
			if servicetype not in self.allV2Data[hubNumber]['services']:				return stateUpdateList
			if serviceId not in self.allV2Data[hubNumber]['services'][servicetype]: 	return stateUpdateList

			services = self.allV2Data[hubNumber]['services'][servicetype][serviceId]

			if "buttonNumber" not in services: 											return stateUpdateList
			buttonNumber = services['buttonNumber']
			if buttonNumber < 1: 														return stateUpdateList

			button_report = eventDict[servicetype]['button_report']
			if "event" not in button_report: 											return stateUpdateList

			event = button_report['event']
			buttonMap = {"initial_press": "On", "repeat":"Hold", "short_release":"ReleaseShort", "long_release":"ReleaseLong", "long_press":"LongPress"}
			if event in ['initial_press']: onOff = True
			else:						   onOff = False

			stateName = "button"+str(buttonNumber)+buttonMap.get(event,"")
			#  leave state on for 2 secs  do not react to off right away, come very fast
			if onOff: stateUpdateList = self.checkIfUpdateState(indigoDevice, "onOffState", 		onOff, stateUpdateList=stateUpdateList )

			stateUpdateList = self.incrementEventNumber( indigoDevice,  stateUpdateList)

			stateUpdateList = self.checkIfUpdateState(indigoDevice, stateName, 			"On",   				stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(indigoDevice, "lastButtonPressed",str(buttonNumber), 		stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(indigoDevice, "buttonEventId", 	str(nextId),  			stateUpdateList=stateUpdateList )
			self.delayedActionThread['actions'].put({"executionTime":time.time()+2 , "devid":indigoDevice.id, "state":"onOffState", "value": False,  "uiValue":""})
			self.delayedActionThread['actions'].put({"executionTime":time.time()+2 , "devid":indigoDevice.id, "state":stateName, "value": "Off"})
			#if self.decideMyLog("EventApi"): self.indiLOG.log(10,"BUTON :::: event from hub#:{}, id:{}, stateUpdateList:{}".format(hubNumber, id1, stateUpdateList))


		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_tamper_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
			"id": "e6245fc6-c9ea-4caa-a06f-b5cc6b64f278",
			"owner": {          "rid": "86dbb3e0-7b45-453d-8f87-0ac0918b98c9",          "rtype": "device"        },
			 "tamper_reports": [{"changed": "2026-02-02T17:54:26.466Z",            "source": "battery_door",            "state": "tampered"  / "not_tampered"  } ],
			"type": "tamper"

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
	"""
		try:
			#if not self.pluginPrefs.get("useApi2ForSensorEvents", False): return stateUpdateList
			#f self.decideMyLog("EventApi"): self.indiLOG.log(20,"into:{:20}, eventDict:{}".format(servicetype, eventDict))
			rep = servicetype+"_reports"
			if rep not in eventDict: 				return stateUpdateList
			if len(eventDict[rep]) ==0:
				#if self.decideMyLog("EventApi"): self.indiLOG.log(20,"into:{:20}, eventDict:{}".format(servicetype, eventDict))
				self.indiLOG.log(20,"into:{:20}, bad data eventDict:{}".format(servicetype, eventDict))
				return 	stateUpdateList

			if "state" in eventDict[rep][0]:
				state = eventDict[rep][0]['state']
				on = state == "tampered"
				if servicetype in indigoDevice.states and indigoDevice.states[servicetype] != on:
					stateUpdateList = self.checkIfUpdateState(indigoDevice, "tamper", on, 											stateUpdateList=stateUpdateList)

			stateUpdateList = self.incrementEventNumber( indigoDevice,  stateUpdateList)

		except Exception:
			self.indiLOG.log(40,"tamper:  dev:{}; eventDict:{}".format(indigoDevice.name, eventDict), exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_contact_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
				"contact_report": {          "changed": "2026-02-02T17:51:11.426Z",          "state": "contact"    /  "no_contact"     },
				"id": "e6245fc6-c9ea-4caa-a06f-b5cc6b64f278",
				"owner": {          "rid": "86dbb3e0-7b45-453d-8f87-0ac0918b98c9",          "rtype": "device"        },
				"type": "contact"

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			#if self.decideMyLog("EventApi"): self.indiLOG.log(20,"into:{:20}, eventDict:{}".format(servicetype, eventDict))
			rep = servicetype+"_report"
			if rep not in eventDict: 	return stateUpdateList
			if eventDict[rep] is not None:  
				if "state" in eventDict[rep]:
					state = eventDict[rep]['state']
					on = state == "contact"
					if servicetype in indigoDevice.states and indigoDevice.states[servicetype] != state:
						stateUpdateList = self.checkIfUpdateState(indigoDevice, servicetype, state, 											stateUpdateList=stateUpdateList)
						if not on: 				sensorIcon = indigo.kStateImageSel.MotionSensorTripped
						else:					sensorIcon = indigo.kStateImageSel.MotionSensor
						stateUpdateList = self.checkIfUpdateState(indigoDevice, 'onOffState', on,  uiValue= "closed" if on else "open", uiImage=sensorIcon,	stateUpdateList=stateUpdateList)
	
						stateUpdateList = self.incrementEventNumber( indigoDevice,  stateUpdateList)

			if "enabled" in eventDict:
					#if  self.decideMyLog("EventApi"): self.indiLOG.log(20,"contac setting enbaled {}".format(eventDict['enabled']))
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'enabled', 			eventDict['enabled'], 				stateUpdateList=stateUpdateList)


		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_motion_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		Update motion detection state and sensitivity from motion service events received via V2 HueEvL.

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			if self.decideMyLog("EventApi"): self.indiLOG.log(self.sendDeviceUpdatesTo,"into:{:20}, eventDict:{}".format(servicetype, eventDict))

				

			if "sensitivity" in eventDict:
				sData = eventDict['sensitivity']
				sensitivity = sData.get('sensitivity',"")
				sensitivityMax = sData.get('sensitivity_max',"")
				sensitivitySet = sData.get('set',"")
				#if sensitivitySet 	!= "": stateUpdateList = self.checkIfUpdateState(indigoDevice, 'sensitivitySet',	sensitivitySet, stateUpdateList=stateUpdateList)
				if sensitivity		!= "": stateUpdateList = self.checkIfUpdateState(indigoDevice, 'sensitivity', 		sensitivity, 	stateUpdateList=stateUpdateList )
				if sensitivityMax 	!= "": stateUpdateList = self.checkIfUpdateState(indigoDevice, 'sensitivityMax',	sensitivityMax, stateUpdateList=stateUpdateList )

			if "motion" in eventDict and "motion" in eventDict['motion']:
				#rep = servicetype+"_report"
				#if  eventDict[servicetype] is None: return stateUpdateList
				#if rep not in eventDict[servicetype]: return stateUpdateList
				#if self.decideMyLog("EventApi"): self.indiLOG.log(10,"into:{:20}: pass 1".format(servicetype))
				#event = eventDict[servicetype][rep]
				updated = datetime.datetime.now().strftime(_defaultDateStampFormat)
				stateUpdateList = self.checkIfUpdateState(indigoDevice, 'updated', updated, stateUpdateList=stateUpdateList)
				sData = eventDict['motion']
				motionValid = sData.get('motion_valid', False)
				if motionValid:
					on = sData['motion']
					if on: 					sensorIcon = indigo.kStateImageSel.MotionSensorTripped
					else:					sensorIcon = indigo.kStateImageSel.MotionSensor
					if on:
							stateUpdateList = self.incrementEventNumber( indigoDevice,  stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'onOffState', on,  uiImage=sensorIcon,	stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(indigoDevice, 'motionValid', motionValid, 												stateUpdateList=stateUpdateList)


			#if self.decideMyLog("EventApi"): self.indiLOG.log(10,"into:{:20}: stateUpdateList:{}".format(servicetype, stateUpdateList))

		except Exception:
			self.indiLOG.log(40,f"device:{indigoDevice.name}, \neventDict:{eventDict}, \nervicetype:{servicetype}", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_temperature_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		Update temperature state from temperature service events received via V2 HueEvL.

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		return self.fillTemperature(servicetype, indigoDevice, eventDict, stateUpdateList)

	######################
	########################################
	def fillTemperature(self, servicetype, indigoDevice, eventDict, stateUpdateList):
		"""
		Update temperature report state from a temperature sensor event dict.

		Args:
		    servicetype (str): the Hue API v2 service type string
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:

			#if self.decideMyLog("EventApi"): self.indiLOG.log(10,"into:{:20}: pass 1".format(servicetype))
			rep = servicetype+"_report"
			if rep not in eventDict[servicetype]: return stateUpdateList
			if eventDict[servicetype][rep] is None: return stateUpdateList

			event = eventDict[servicetype][rep]
			if "changed" in event:
				updated = datetime.datetime.fromisoformat(event['changed']).strftime(_defaultDateStampFormat)
			else:
				updated = datetime.datetime.now().strftime(_defaultDateStampFormat)
			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'updated', updated, stateUpdateList=stateUpdateList)

			if servicetype in eventDict[servicetype]:
				sensorOffset = indigoDevice.pluginProps.get('sensorOffset', 0)
				try:
					sensorOffset = round(float(sensorOffset), 1)
				except Exception:
					# If there's any conversion error, just use a zero offset.
					sensorOffset = 0.0
				# Get the temperature scale specified in the device settings.
				temperatureScale = indigoDevice.pluginProps.get('temperatureScale', "c").upper()

				temperature = eventDict[servicetype][servicetype]
				temperatureC = round(temperature + sensorOffset, 1)
				temperatureF = round((float(temperature) + sensorOffset) * 9.0 / 5.0 + 32.0,1)
				if temperatureScale != "C":
					sensorValue   = temperatureF
				else:
					sensorValue   = temperatureC

				stateUpdateList = self.checkIfUpdateState(indigoDevice, 'temperatureF', temperatureF,  uiValue= "{} \xba{}".format(temperatureF, temperatureScale),  stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(indigoDevice, 'temperatureC', temperatureC,  uiValue= "{} \xba{}".format(temperatureC, temperatureScale),  stateUpdateList=stateUpdateList)
				stateUpdateList = self.checkIfUpdateState(indigoDevice, 'sensorValue',  temperature,   uiValue= "{} \xba{}".format(sensorValue,  temperatureScale), uiImage=indigo.kStateImageSel.TemperatureSensor, stateUpdateList=stateUpdateList)

			stateUpdateList = self.incrementEventNumber( indigoDevice,  stateUpdateList)

			#if self.decideMyLog("EventApi"): self.indiLOG.log(10,"into:{:20}: stateUpdateList:{}".format(servicetype, stateUpdateList))

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList



	######################
	########################################
	def fillIndigoStatesWithApi2_grouped_light_level_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
	{'id': '728084f3-1030-4c8e-ad10-4c2a4a491885', '
	light': {'light_level_report': {'changed': '2026-01-24T20:18:28.174Z', 'light_level': 0}},
	'owner': {'rid': 'bc8855fd-55b3-479d-a99d-2fe7342d9884', 'rtype': 'room'}, '
	type': 'grouped_light_level'}

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			#self.indiLOG.log(20,"into:{:20}, eventDict:{}".format("light_level", eventDict))
			stateUpdateList = self.fillLight_levels(servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_light_level_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		{'id': 'bfdd4fd6-835d-4d1d-b89d-c1f76dfa4444', 'id_v1': '/sensors/128',
		'light': {'light_level': 0, 'light_level_report': {'changed': '2025-11-10T18:06:26.508Z', 'light_level': 0}, 'light_level_valid': True},
		 'owner': {'rid': '65b07c3f-8f50-4ea9-b035-e809ef87b325', 'rtype': 'device'}, 'type': 'light_level'}

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""

		try:
			#if self.decideMyLog("EventApi"): self.indiLOG.log(10,"into:{:20}, eventDict:{}".format("light_level", eventDict))
			stateUpdateList = self.fillLight_levels(servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillLight_levels(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList):
		"""
		Update luminance and dark/daylight threshold states from light level service events via V2 HueEvL.

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:

			if eventDict is None: 										return stateUpdateList
			if 'light' not in eventDict: 								return stateUpdateList
			if 'light_level_report' not in eventDict['light'] :			return stateUpdateList
			if 'light_level' not in eventDict['light']['light_level_report']:	return stateUpdateList

			darkThreshold = 65534
			thresholdOffset = 7000

			luminanceRaw = eventDict['light']['light_level_report']['light_level']
			try:
				luminance = round(pow(10.0, (luminanceRaw - 1.0) / 10000.0),1)
				darkThreshold = pow(10.0, (darkThreshold - 1.0) / 10000.0)
				thresholdOffset = pow(10.0, (thresholdOffset - 1.0) / 10000.0)
			except TypeError:
					# In rare circumstances, the value returned from the Hue bridge for
					# luminanceRaw might not be a number.  Rather than throw a Python
					# error in the Indigo log, let's just ignore the error and set
					# the lux value and the thresholds to 0 for now.
					return stateUpdateList

			darkThreshold = 10
			thresholdOffset = 0.0

			# If the luminanceRaw value is 0, that means the light level is below
			# detectable levels, which should be reported as a light level of 0 lux.
			if luminanceRaw == 0:
				luminance = 0.0


			# Determine to how many decimal places the sensor value should be
			# rounded based on how much luminance there is.
			if 0 < luminance < 10:
				sensorPrecision = 2
			elif 10 <= luminance < 100:
				sensorPrecision = 1
			else:
				sensorPrecision = 0
			# Now round and set the sensorValue.
			if sensorPrecision > 0:
				sensorValue = round(luminance, sensorPrecision)
			else:
				sensorValue = int(round(luminance, 0))
			sensorUiValue = "{} lux".format(sensorValue)
			if sensorValue > darkThreshold: 	daylight = True;  dark = False
			else:							 	daylight = False; dark = True

			if daylight:
				sensorIcon = indigo.kStateImageSel.LightSensorOn
			else:
				sensorIcon = indigo.kStateImageSel.LightSensor

			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'dark', 			dark, 			stateUpdateList=stateUpdateList )
			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'daylight', 		daylight, 		stateUpdateList=stateUpdateList )

			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'luminance', 		round(luminance,1), decimalPlaces=sensorPrecision , stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'luminanceRaw',		luminanceRaw, decimalPlaces=sensorPrecision ,	stateUpdateList=stateUpdateList)
			stateUpdateList = self.checkIfUpdateState(indigoDevice, 'sensorValue', 		sensorValue, decimalPlaces=sensorPrecision,	uiValue=sensorUiValue, uiImage=sensorIcon,  	stateUpdateList=stateUpdateList, )

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def doLightUpdate(self, hubNumber, indigoDevice, eventDict, stateUpdateList, doPrint=False):
		"""
		Update on/off, brightness, color, and temperature states from a V2 HueEvL light event dict.

		Args:
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    stateUpdateList (list): accumulated list of state update dicts for batch update
		    doPrint (bool, default False): if True, log the HTTP request/response details

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			found = True
			on = None
			mirek = None
			dType = 0
			doprint0 =  doPrint# or indigoDevice.id == 1269133849
			
			ll = len(stateUpdateList)
			upDateOn = False
			logChanges =  doprint0 or (self.pluginPrefs['logAnyChanges'] == "yes")   or   self.trackSpecificDevice == indigoDevice.id   or   (self.pluginPrefs['logAnyChanges'] == "leaveToDevice" and indigoDevice.pluginProps.get('logChanges', True))
			if self.trackSpecificDevice == indigoDevice.id:	sendLog = 20
			else: 										    sendLog = self.sendDeviceUpdatesTo

			if eventDict is None: return stateUpdateList
			test = False

			def toLevel(b):
				# round to nearest, but never report 0 for a light that is lit (same rule as the V1 path,
				# parseOneHueLightDataV1): a lamp at <0.5% brightness otherwise rounds to brightnessLevel 0,
				# so the device shows off and then flaps off/on at every ~131 s full refresh.
				lvl = int(b + 0.5)
				if lvl == 0 and b > 0:
					lvl = 1
				return lvl

			previous = self.deviceUpdateList.get(indigoDevice.id, list())


			if "on" in eventDict:
				on = eventDict['on'].get("on", False)
			else:
				on = indigoDevice.onState
			
			if logChanges: self.indiLOG.log(sendLog,"doLightUpdate  indigoDevice:{}, 1.  on:{}, ==> eventDict:{}, \n>>{}<<".format(indigoDevice.id, on,  eventDict, previous ))
			
			# events carry only changed properties; if "dimming" is absent keep the last known
			# brightness instead of defaulting to 100 (else ct/color-only events reset it)
			
			if previous != list():
				cc = 0
				for item  in previous:
					if logChanges: self.indiLOG.log(sendLog,"doLightUpdate  indigoDevice:{}, 1.  item:{} ".format(indigoDevice.id, item ))
					if item.get("key", "None") == "onOffState":
						on = item["value"] or on 
						cc += 1
						
					if "dimming" not in eventDict:	
						if item.get("key", "None") == "brightnessLevel":
							eventDict['dimming'] = dict()
							eventDict['dimming']["brightness"] = item["value"]
							cc += 1
					if cc > 1: break
					
			if logChanges: self.indiLOG.log(sendLog,"doLightUpdate  indigoDevice:{}, 1.  on:{}, ==> eventDict:{}, \n>>{}<<".format(indigoDevice.id, on,  eventDict, previous ))

			
			if on:
				brightness = float(indigoDevice.states.get("brightness_on", indigoDevice.states.get("brightnessLevel", 100)))
			else:
				brightness = 0

			updProps = False
			brightness_on = int(indigoDevice.states.get("brightness_on",brightness))
				
			if "dimming" in eventDict:
					brightness = eventDict['dimming'].get("brightness",0)
					test = True
					if on:
						stateUpdateList = self.checkIfUpdateState(indigoDevice, 'brightnessLevel', toLevel(brightness), stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'brightness_on', toLevel(brightness), stateUpdateList=stateUpdateList)
					if logChanges: self.indiLOG.log(sendLog,"doLightUpdate  indigoDevice:{}, 2. brightness:{}   stateUpdateList:{}".format(indigoDevice.id, int(brightness), stateUpdateList))
				
			# for hue groups (zone and rooms) the bridge aggregate (brightness, colour)
			# may not reflect actual per-light states — always delegate to the
			# configured recalculation so we read from individual light states.
			# This fires on ANY group SSE event: brightness-only, ct-only, colour-only.
			if indigoDevice.deviceTypeId == "hueGroup":
				# An explicit off in the group's own grouped_light event is authoritative for the whole
				# group — honour it directly rather than delegating to the member/bridge recalculation.
				# The recalc (calculate: averages only ON members; readv1: bridge aggregate) could leave
				# the group showing on after an off command (brightness changes worked, turn-off did not).
				if "on" in eventDict and not on:
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'brightnessLevel', 0, stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'onOffState', False,
						uiImage=indigo.kStateImageSel.DimmerOff, stateUpdateList=stateUpdateList, calledFrom="doLightUpdate")
					return stateUpdateList
				lookupColors = indigoDevice.pluginProps.get("lookupColors","calculate")
				token = time.time()
				self._latestGroupActionToken[indigoDevice.id] = token
				if lookupColors == "readv1":
					# read the single group's V1 state 1 s after the event so the bridge has settled the
					# group aggregate (reading too soon returns the pre-command/transitional values)
					self.delayedActionThread['actions'].put({"executionTime":time.time()+1.0 , "getGroupV1Data":indigoDevice.id, "token":token})
					return stateUpdateList
				elif lookupColors == "calculate":
					self.delayedActionThread['actions'].put({"executionTime":time.time()+0.4 , "calculateGroupColor":indigoDevice.id, "token":token})
					return stateUpdateList
				elif lookupColors == "compare":
					self.delayedActionThread['actions'].put({"executionTime":time.time()+1.0 , "compareGroupCalculations":indigoDevice.id, "token":token})
					return stateUpdateList
				# lookupColors == "no": fall through to normal bridge-aggregate processing
					

			if "color_temperature" in eventDict:
				if "mirek" in eventDict['color_temperature']:
					mirek = eventDict['color_temperature']['mirek']
					mirek_valid = eventDict['color_temperature']['mirek_valid']
					if mirek_valid:
						colorTemp = int(round(1000000.0/max(1.,mirek)))
						dType += 4
						stateUpdateList = self.checkIfUpdateState(indigoDevice, 'colorTemp', 		colorTemp, stateUpdateList=stateUpdateList)
						stateUpdateList = self.checkIfUpdateState(indigoDevice, 'whiteTemperature', colorTemp, stateUpdateList=stateUpdateList)
						if brightness >= 0:
							stateUpdateList = self.checkIfUpdateState(indigoDevice, 'whiteLevel', 	int(brightness), stateUpdateList=stateUpdateList)

			if "color" in eventDict:
				if "xy" in eventDict['color']:
					x = eventDict['color']['xy'].get("x",0.0)
					y = eventDict['color']['xy'].get("y",0.0)
					dType += 8
					colorX = max(0.00001, x)
					colorY = max(0.00001, y)
					xyY = xyYColor(colorX, colorY, brightness/100.)
					rgb = xyY.convert_to('rgb') # rgb comes out 0-255,
					# Recover hue/saturation through the SAME gamut model the plugin uses to SEND colour:
					# doHSB/doRGB send via Converter(gamut).rgb_to_xyY, so reading back with colormath's direct
					# xyY->hsv is a different, non-inverse chain and the white-level slider (whiteLevel =
					# 100 - saturation) would not round-trip. xy_to_rgb is the gamut-aware inverse, so what the
					# slider sets comes back (except at full saturation, where the lamp gamut is the real limit).
					gamutId = indigoDevice.pluginProps.get('gamut', 'C').upper()
					if   gamutId == 'B':	_convIn = Converter(GamutB)
					elif gamutId == 'A':	_convIn = Converter(GamutA)
					else:					_convIn = Converter(GamutC)
					_rIn, _gIn, _bIn = _convIn.xy_to_rgb(colorX, colorY, 1.0)
					hsb = RGBColor(_rIn, _gIn, _bIn).convert_to('hsv')
					hue = int(round(hsb.hsv_h * 182.0))
					saturation = int(round(hsb.hsv_s * 100))
					cr 	= rgb.rgb_r
					colorRed 	= int(rgb.rgb_r*self.rgbIndigoMax / self.rgbmaxAPi2/2.55 +0.5)
					colorGreen 	= int(rgb.rgb_g*self.rgbIndigoMax / self.rgbmaxAPi2/2.55 +0.5)
					colorBlue 	= int(rgb.rgb_b*self.rgbIndigoMax / self.rgbmaxAPi2/2.55 +0.5)
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'saturation', 	saturation, stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'whiteLevel', 100 - saturation, stateUpdateList=stateUpdateList )
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'colorX', 		colorX,  decimalPlaces=4, 	stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'colorY', 		colorY,  decimalPlaces=4, 	stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'colorRed', 	colorRed,  decimalPlaces=1, 	stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'colorGreen', 	colorGreen,  decimalPlaces=1, stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'colorBlue', 	colorBlue,  decimalPlaces=1, 	stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'brightness_on', toLevel(brightness), stateUpdateList=stateUpdateList)
					if on:
						stateUpdateList = self.checkIfUpdateState(indigoDevice, 'brightnessLevel', 	toLevel(brightness),  decimalPlaces=1, stateUpdateList=stateUpdateList)
						stateUpdateList = self.checkIfUpdateState(indigoDevice, 'redLevel', 	colorRed,  decimalPlaces=1, 	stateUpdateList=stateUpdateList)
						stateUpdateList = self.checkIfUpdateState(indigoDevice, 'greenLevel', 	colorGreen,  decimalPlaces=1, stateUpdateList=stateUpdateList)
						stateUpdateList = self.checkIfUpdateState(indigoDevice, 'blueLevel', 	colorBlue,  decimalPlaces=1,	stateUpdateList=stateUpdateList)
					else:
						stateUpdateList = self.checkIfUpdateState(indigoDevice, 'redLevel', 	0,  decimalPlaces=1, 	stateUpdateList=stateUpdateList)
						stateUpdateList = self.checkIfUpdateState(indigoDevice, 'greenLevel', 	0,  decimalPlaces=1, stateUpdateList=stateUpdateList)
						stateUpdateList = self.checkIfUpdateState(indigoDevice, 'blueLevel', 	0,  decimalPlaces=1,	stateUpdateList=stateUpdateList)
					
					if logChanges: self.indiLOG.log(sendLog,"doLightUpdate  indigoDevice:{}, 3. color:{} brightness:{},  stateUpdateList:{}".format(indigoDevice.id, eventDict['color'], brightness, stateUpdateList))
					if logChanges: self.indiLOG.log(sendLog,"doLightUpdate                   4. brightness:{}, cr:{},  colorRed:{}, colorGreen:{}, norm:{}".format(brightness, cr, colorRed, colorGreen, self.rgbIndigoMax / self.rgbmaxAPi2/2.55 ))

			# update colorMode from what the V2 event actually contained:
			# bit 4 = valid color_temperature (mirek_valid True)  → "ct"
			# bit 8 = xy color data present                       → "xy"
			# both bits set → light is in ct mode (xy was derived from ct)
			if dType & 4:
				stateUpdateList = self.checkIfUpdateState(indigoDevice, 'colorMode', "ct", stateUpdateList=stateUpdateList)
			elif dType & 8:
				stateUpdateList = self.checkIfUpdateState(indigoDevice, 'colorMode', "xy", stateUpdateList=stateUpdateList)

			# onOffState must follow 'on' regardless of brightness: a light can report on=True with
			# brightness 0 (e.g. an on/off-only event), in which case gating the onOffState update on
			# brightness>0 would leave the device stuck showing off. Update brightness only when >0.
			if on:
				stateUpdateList = self.checkIfUpdateState(indigoDevice, 'onOffState', True,
					uiImage=indigo.kStateImageSel.DimmerOn,  stateUpdateList=stateUpdateList, calledFrom="doLightUpdate")
				if brightness > 0:
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'brightnessLevel', toLevel(brightness), stateUpdateList=stateUpdateList)
					stateUpdateList = self.checkIfUpdateState(indigoDevice, 'brightness_on', toLevel(brightness), stateUpdateList=stateUpdateList)
			else:
				stateUpdateList = self.checkIfUpdateState(indigoDevice, 'onOffState', False,
					uiImage=indigo.kStateImageSel.DimmerOff,   stateUpdateList=stateUpdateList, calledFrom="doLightUpdate")

			if logChanges: self.indiLOG.log(sendLog,"doLightUpdate  indigoDevice:{}, 5. on:{}  stateUpdateList:{}".format(indigoDevice.id, on, stateUpdateList))

			# When an individual light changes colour or temperature, refresh every
			# parent group that contains it.  The bridge reliably sends grouped_light
			# SSE events when brightness changes but may omit them for ct-only changes
			# on non-commanding groups (e.g. a Room that shares lights with the Zone
			# the command was sent to).  Triggering here from the light event closes
			# that gap.  Token deduplication absorbs duplicates if grouped_light events
			# do arrive for the same group in the same batch.
			_dat = getattr(self, 'delayedActionThread', None)
			if indigoDevice.deviceTypeId != "hueGroup" and dType != 0 and _dat:
				_queue = _dat.get('actions')
				if _queue is not None:
					id_v1_parts = indigoDevice.states.get("id_v1", "").split("/")
					if len(id_v1_parts) == 3 and id_v1_parts[1] == "lights":
						lightV1Id = id_v1_parts[2]
						for grpDevId in list(self.deviceCopiesFromIndigo):
							grp = self.deviceCopiesFromIndigo[grpDevId]
							if grp.deviceTypeId != "hueGroup": continue
							if str(grp.states.get("bridge", "")) != hubNumber: continue
							if lightV1Id not in grp.states.get("lightIds", "").strip(",").split(","): continue
							lookupColors = grp.pluginProps.get("lookupColors", "calculate")
							token = time.time()
							self._latestGroupActionToken[grp.id] = token
							if lookupColors == "readv1":
								_queue.put({"executionTime": time.time()+1.0, "getGroupV1Data":        grp.id, "token": token})
							elif lookupColors == "calculate":
								_queue.put({"executionTime": time.time()+0.4, "calculateGroupColor":   grp.id, "token": token})
							elif lookupColors == "compare":
								_queue.put({"executionTime": time.time()+1.0, "compareGroupCalculations": grp.id, "token": token})

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def fillIndigoStatesWithApi2_light_Events(self, servicetype, hubNumber, indigoDevice, eventDict, indigoId, nextId, vType, id1, evType, serviceId,  stateUpdateList, doPrint=False):
		"""
		Update light device states from a V2 HueEvL light service event by delegating to doLightUpdate.

		Args:
		    servicetype (str): the Hue API v2 service type string
		    hubNumber (str): the bridge/hub number key (e.g. '0', '1')
		    indigoDevice (indigo.device): the Indigo device to update
		    eventDict (dict): the parsed Hue HueEvL event data dictionary
		    indigoId (int): the Indigo device ID
		    nextId (int): the incrementing HueEvL event sequence number
		    vType (str): the Hue resource type string from the event
		    id1 (str): the Hue resource ID from the event
		    evType (str): the event type string (e.g. 'update', 'add')
		    serviceId (str): the Hue service UUID string from the event
		    stateUpdateList (list): accumulated list of state update dicts for batch update
		    doPrint (bool, default False): if True, log the HTTP request/response details

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			stateUpdateList = self.doLightUpdate(hubNumber, indigoDevice, eventDict, stateUpdateList, doPrint= doPrint)
			#if self.decideMyLog("EventApi"): self.indiLOG.log(10,"into:{:20}, stateUpdateList:{}".format(servicetype, stateUpdateList))

		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


	######################
	########################################
	def incrementEventNumber(self, indigoDevice,  stateUpdateList):
		"""
		Increment the eventNumber state by one and append it to the state update list.

		Args:
		    indigoDevice (indigo.device): the Indigo device to update
		    stateUpdateList (list): accumulated list of state update dicts for batch update

		Returns:
		    list: updated stateUpdateList with any new state updates appended
		"""
		try:
			eventNumber = indigoDevice.states['eventNumber']
			try: eventNumber = int(eventNumber)
			except: eventNumber = 0
			stateUpdateList =  self.checkIfUpdateState(indigoDevice, 'eventNumber', 			eventNumber+1, 				stateUpdateList=stateUpdateList)
		except Exception:
			self.indiLOG.log(40,"", exc_info=True)
		return stateUpdateList


####---------------------------receive events  END --------------------------------####


##################################################################################################################
####-----------------  valiable formatter for different log levels ---------
# call with:
# formatter = LevelFormatter(fmt='<default log format>', level_fmts={logging.INFO: '<format string for info>'})
# handler.setFormatter(formatter)
class LevelFormatter(logging.Formatter):
####-------------------------------------------------------------------------####

	# __init__
	########################################
	def __init__(self, fmt=None, datefmt=None, level_fmts=None, level_date=None):
		"""
		Initialize LevelFormatter by building per-level Formatter instances from the level_fmts dict.

		Args:
		    fmt (str, default None): the log format string
		    datefmt (str, default None): the date format string
		    level_fmts (dict, default None): mapping of log level int to format string
		    level_date (dict, default None): mapping of log level int to date format string

		Returns:
		    None
		"""
		if level_date is None: level_date = dict()
		if level_fmts is None: level_fmts = dict()
		self._level_formatters = dict()
		self._level_date_format = dict()
		for level, formt in level_fmts.items():
			# Could optionally support level names too
			self._level_formatters[level] = logging.Formatter(fmt=formt, datefmt=level_date[level])
		# self._fmt will be the default format
		super(LevelFormatter, self).__init__(fmt=formt, datefmt=datefmt)

####-------------------------------------------------------------------------####

	# format
	########################################
	def format(self, record):
		"""
		Format a log record using the per-level formatter if one exists, otherwise use the default.

		Args:
		    record (logging.LogRecord): the log record to format

		Returns:
		    str: the formatted log message string
		"""
		if record.levelno in self._level_formatters:
			return self._level_formatters[record.levelno].format(record)

		return super(LevelFormatter, self).format(record)



