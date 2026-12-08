# SPDX-FileCopyrightText: 2024 European Centre for Medium-Range Weather Forecasts (ECMWF)
# SPDX-License-Identifier: Apache-2.0

# practice python script that tests downloads from WMO lead centre.

# Imports grouped per PEP 8 (standard library, third party, local) and sorted.
# download_forecast is kept for the commented-out example below.
from acacia_s2s_toolkit.download_forecast import download_forecast  # noqa: F401
from acacia_s2s_toolkit.download_hindcast import download_hindcast

rf_enslags = [-1]
fcdate = '20251120'

# Fixed: the calls used arguments that do not exist (location_name, leadtime_hour,
# fc_time) and passed the model name where the variable belongs.
# download_forecast('tp', model='ECMWF', fcdate='20251101', fc_enslags=[-1], end_lt=48,
#                   area=[20, -20, -40, 50])
download_hindcast('tp', model='ECMWF', fcdate=fcdate, area='madagascar', end_lt=27 * 24,
                  rf_years=None, rf_enslags=rf_enslags, verbose=True)
