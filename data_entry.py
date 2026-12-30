"""
    data_logger.py
    Records data from various sensors

    Copyright (C) 2026 Clear Creek Scientific

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""
import os
import ccs_base
import argparse
import logging
import subprocess
import time
from importlib import import_module
import datetime as dt

from ccs_dlconfig import config
from ccs_dlconfig import interpret_boolean_value
from ccs_dlconfig import manifest 

import xml.etree.ElementTree as et

NAME                                = 'data_entry'
SENSOR_MODULE_DIR                   = 'sensormods'
MANIFEST_FILE                       = 'manifest.xml'
MANIFEST_SUFFIX                     = '-manifest.xml'
MANIFESTS_DIR                       = 'manifests'

COLLECT_SUFFIX                      = '_ccs_data_entry.csv'
LOG_SUFFIX                          = '_ccs_data_entry.log'

TAG_ACTIVE            = 'active'
TAG_INTERNAL          = 'internal'
TAG_MANAGER           = 'manager'
TAG_MODULE_CONFIG     = 'module-config'
TAG_NAME              = 'name'
TAG_SENSOR            = 'sensor'
TAG_SENSORS           = 'sensors'
TAG_SENSOR_CONFIG     = 'sensor-config'
TAG_SCHEDULE          = 'schedule'
TAG_USE_NTP           = 'use-ntp'
TAG_VERSION           = 'version'

INFO_MSG               = 0
ERROR_MSG              = 1

g_done = False
g_collect = True
g_config = None
g_trigger_set = False

def logmsg(tag,msg,level=0):
    global g_config
    if hasattr(g_config,'log_path') and None is not g_config.log_path:
        if (level == 0 and g_info_count <= MAX_REPORTED_INFO_MSGS) or (g_error_count <= MAX_REPORTED_ERRORS):
            with open(g_config.log_path,'a') as fd:
                ts = dt.datetime.now(dt.UTC)
                s = ts.strftime('%Y-%m-%d %H:%M:%S ') + '[' + tag + '] ' + msg + '\n'
                fd.write(s)

class CollectionEvent(object):

    def __init__(self):
        self.sensors = list()
        self.settings = list()
        self.path = None
        self.ticks = 0
        self.header_written = False

    def __str__(self):
        rv = ''
        for s in self.sensors:
            rv += 'name: ' + s.get_label()
            rv += ', '
        return rv

class SensorSettings(object):

    def __init__(self):
        self.name = None
        self.active = False
        self.period = 0
        self.rollover_max = 0
        self.rollover_count = 0
        self.config = None

    def __repr__(self):
        rv = ''
        rv += 'name: ' + str(self.name) + ', active: ' + str(self.active) + ', period: ' + str(self.period) + ', rollover_max: ' + str(self.rollover_max)
        return rv

class LoggerSettings(config.Settings):

    def __init__(self):
        super().__init__()
        self.sensor_settings = list()
        self.log_path = None
        self.schedule = None
        self.version = None
        self.use_ntp = True

    def read(self,path):
        super().read(path)
        if None is not self.log_dir:
            ts = dt.datetime.now(dt.UTC)
            name = ts.strftime('%Y%m%d%H%M%S') + LOG_SUFFIX
            self.log_path = os.path.join(g_config.log_dir,name)
        else:
            self.log_path = '/tmp/data_logger.log'

        sensors = self.root.find(TAG_SENSORS)
        if None is not sensors:
            for sensor_node in sensors:
                new_sensor_settings = SensorSettings() 
                name_node = sensor_node.find(TAG_NAME)
                if None is not name_node:
                    new_sensor_settings.name = name_node.text.strip()
                schedule = sensor_node.find(TAG_SCHEDULE)
                period_node = schedule.find(TAG_PERIOD)
                new_sensor_settings.period = int(period_node.text.strip())
                rcount = schedule.find(TAG_ROLLOVER_COUNT)
                if None is not rcount:
                    new_sensor_settings.rollover_max = int(rcount.text.strip())
                config_node = sensor_node.find(TAG_SENSOR_CONFIG)
                if None is not config_node:
                    new_sensor_settings.config = et.tostring(config_node).decode('utf-8') 
                self.sensor_settings.append(new_sensor_settings)
        else:
            logmsg(NAME,"No sensor module configuration found",ERROR_MSG)

        if new_sensor_settings.period <= 0:
            new_sensor_settings.period = 1
        if new_sensor_settings.rollover_max < 0:
            new_sensor_settings.rollover_max = 0

        internal = self.root.find(TAG_INTERNAL)
        if None is not internal:
            version = internal.find(TAG_VERSION)
            if None is not version:
                    self.version = version.text.strip()
            ntp = internal.find(TAG_USE_NTP)
            if None is not ntp:
                    self.use_ntp = interpret_boolean_value(ntp.text.strip())
        else:
            logmsg(NAME,"No internal configuration found",INFO_MSG)


class CcsLogger(object):

    def __init__(self):
        self.sensors = list()
        self.load_sensor_modules()

    def get_sensor_settings(self,name):
        global g_config
        rv = None
        for ss in g_config.sensor_settings:
            if name == ss.name:
                rv = ss
                break
        return rv

    def get_sensor(self,name):
        rv = None
        for s in self.sensors:
            if s.get_label() == name:
                rv = s
                break
        return rv

    def load_sensor_modules(self):
        if False == os.path.exists(SENSOR_MODULE_DIR):
            os.mkdir(SENSOR_MODULE_DIR,mode=0o755)
        files = os.listdir(SENSOR_MODULE_DIR)
        for f in files:
            fullpath = os.path.join(SENSOR_MODULE_DIR,f)
            if os.path.isdir(fullpath):
                continue
            if f.endswith('.py'):
                if '__init__.py' != f:
                    f = f[:-3]
                    name = SENSOR_MODULE_DIR + '.' + f
                    try:
                        mod = import_module(name)
                        if hasattr(mod,"load"):
                            obj = mod.load()
                            obj.sensor_name = f
                            if hasattr(obj,'set_log_callback'):
                                obj.set_log_callback(logmsg)
                            sensor_settings = self.get_sensor_settings(f)
                            if None is not sensor_settings:
                                if hasattr(obj,'set_config'):
                                    obj.set_config(sensor_settings.config)
                            self.sensors.append(obj)

                            mf = manifest.Manifest()
                            mf_path = os.path.join(SENSOR_MODULE_DIR,MANIFESTS_DIR)
                            if os.path.exists(mf_path):
                                mf_path = os.path.join(mf_path,f + MANIFEST_SUFFIX)
                                mf.read(mf_path)
                            if (None is not mf.commit) and (len(mf.commit) > 0):
                                logmsg(NAME,'Loaded sensor module: ' + f + ' [commit: ' + str(mf.commit) + ']',INFO_MSG)
                            else:
                                logmsg(NAME,'Loaded sensor module: ' + f,INFO_MSG)
                        else:
                            logmsg(NAME,'Sensor module has no load function: ' + f,ERROR_MSG)
                    except Exception as ex:
                        logmsg(NAME,'Failed to load sensor module ' + f + ': ' + str(ex),ERROR_MSG)

    def collect(self,event):
        event.settings[0].rollover_count += 1

        # If rollover_max is zero, assume that the user wants to just keep the
        # last value collected and not store any other data.
        if event.settings[0].rollover_max == 0:
            if None is not event.path:
                try:
                    os.unlink(event.path)
                except:
                    # Not critical, continue
                    pass
                event.path = None
 
        if (event.path == None) or (event.settings[0].rollover_count >= event.settings[0].rollover_max):
            event.path = self.get_collect_file_path(event)
            event.settings[0].rollover_count = 0

        timestamp = dt.datetime.now(dt.UTC)
        s = timestamp.strftime('%Y%m%d %H:%M:%S')
        event.header_written = True
        with open(event.path,'a') as fd:
            data = tuple()
            if 0 == os.path.getsize(event.path):
                event.header_written = False
            for sensor in event.sensors:
                data += sensor.get_current_values()
            if False == event.header_written:
                header = self.get_header(data)
                fd.write(header + '\n')
                event.header_written = True
            for x in data:
                if 2 == len(x):
                    s += ',' + str(x[1])
            fd.write(s + '\n')

    def get_header(self,dataset):
        s = ccs_base.CCS_UTC_TIMESTAMP_UUID
        for x in dataset:
            s += ',' + str(x[0])
        return s

    def get_collect_file_path(self,event):
        global g_config
        ts = dt.datetime.now(dt.UTC)
        period = '_p' + str(event.settings[0].period) + '_r' + str(event.settings[0].rollover_max)
        name = ts.strftime('%Y%m%d_%H%M%S') + period + COLLECT_SUFFIX
        return os.path.join(g_config.csv_dir,name)

# Call this after reading configuration _and_ after loading sensors
def create_schedule(config,logger):
    schedule = list()
    for ss in config.sensor_settings:
        event = CollectionEvent()
        event.settings.append(ss)
        s = logger.get_sensor(ss.name)
        if None is not s:
            event.sensors.append(s)
        schedule.append(event)

    if len(schedule) > 1:
        config.schedule = list()
        for idx in range(len(schedule)):
            test_event = schedule[idx]
            if test_event.ticks == 0:
                test_event.ticks = 1
                config.schedule.append(test_event)
                for event in schedule:
                    if (test_event != event) and (event.ticks == 0):
                        if (test_event.settings[0].period == event.settings[0].period) and (test_event.settings[0].rollover_max == event.settings[0].rollover_max):
                            event.ticks = 1
                            test_event.sensors.append(event.sensors[0])
                            test_event.settings.append(event.settings[0])
        for event in config.schedule:
            event.ticks = 0
    else:
        config.schedule = schedule

def get_schedule(s,banner):
    rv = str(banner) + '\n'
    for e in s:
        rv += str(e) + '\n'
    return rv

def trigger_handler(signum,frame):
    global g_trigger_set
    if signal.SIGUSR1 == signum:
        g_trigger_set = True

def run(args):
    global g_done
    global g_config

    mf = manifest.Manifest()
    base_path = os.path.dirname(args.config)
    mf_path = os.path.join(base_path,MANIFEST_FILE)
    if os.path.exists(mf_path):
        mf.read(mf_path)
        s = 'Found manifest, logger commit is ' + str(mf.commit)
        logmsg(NAME,s,ERROR_MSG)

    data_logger = CcsLogger()
    create_schedule(g_config,data_logger)

    while True == g_collect:
        if g_trigger_set:
            for event in g_config.schedule:
                data_logger.collect(event)
                event.ticks = 0
                event.ticks += 1
            g_trigger_set = False
        time.sleep(1)


if '__main__' == __name__:
    arg_parser = argparse.ArgumentParser()
    arg_parser.add_argument('-c','--config',required=True,help='Path to config file')
    args = arg_parser.parse_args()

    g_config = LoggerSettings()
    g_config.read(args.config)

    count = 0
    if g_config.use_ntp:
        while True:
            x = subprocess.Popen('timedatectl show',shell=True,stdout=subprocess.PIPE).stdout.read()
            s = x.decode('utf-8')
            if 'CanNTP=yes' in s:
                if 'NTP=yes' in s:
                    if 'NTPSynchronized=yes' in s:
                        break
            count += 1
            if count > 18:
                break
            time.sleep(5)
            
    while False == g_done:
        run(args)


