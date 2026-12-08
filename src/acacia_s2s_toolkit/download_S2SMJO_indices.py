# SPDX-FileCopyrightText: 2024 European Centre for Medium-Range Weather Forecasts (ECMWF)
# SPDX-License-Identifier: Apache-2.0

# script that can downloads forecasted MJO indices from S2S.aux (dependent on Vitart)
# Imports grouped per PEP 8 (standard library, third party, local) and sorted.
# Removed unused: huracanpy, pathlib.Path, yaml, tarfile, requests.
import os  # Added: needed again to delete the downloaded text files
import re
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import xarray as xr

from acacia_s2s_toolkit import argument_output, download_S2Stc_tracks

# this is for sphinx - only functions listed here will have entries in readthedocs API
#__all__ = ["download_forecast_TCtracks", "download_reforecast_TCtracks"]

# The MJO files are in the RMMS folder of the ECMWF aux server. The connection,
# download and date-search code is shared with the cyclone track downloads.
RMMS = "RMMS"


def download_fc_MJO_txt(model,fcdate):
    """Download the real-time forecast MJO text file for one forecast date."""
    # get origin_id for filepath name. Need model for directory
    origin_id = argument_output.output_originID(model, fcdate)

    # create filepath
    mn = model.lower().strip() # model name
    yy = fcdate[:4] # year component
    mm = fcdate[4:6] # month component
    MJO_fn = f"z_s2s_rmm_{origin_id}_prod_rt_{fcdate}00.txt"

    filepath = f"{mn}/real-time/{yy}/{mm}/{MJO_fn}" # creates full filename

    # Changed: the FTP code now lives in one shared function. It also removes the
    # empty file that a failed download used to leave behind.
    return download_S2Stc_tracks._download_from_aux(filepath, MJO_fn, top_folder=RMMS)

def download_rfc_MJO_txt(model,fcdate,rfdate):
    """Download the reforecast MJO text file for one reforecast date and year."""
    # get origin_id for filepath name. Need model for directory
    origin_id = argument_output.output_originID(model, fcdate)

    # create filepath. The year and month in the folder come from fcdate.
    mn = model.lower().strip() # model name
    yy = fcdate[:4] # year component
    mm = fcdate[4:6] # month component
    MJO_fn = f"z_s2s_rmm_{origin_id}_prod_rf_{rfdate}00_{fcdate}.txt"

    filepath = f"{mn}/reforecasts/{yy}/{mm}/{MJO_fn}" # creates full filename

    return download_S2Stc_tracks._download_from_aux(filepath, MJO_fn, top_folder=RMMS)

def resolve_fc_date(model, origin_id, fcdate, use_latest_available=True):
    """Find which forecast date to download from the real-time MJO folder.

    Returns fcdate itself if its file is on the server. Otherwise returns the
    latest earlier date that is (with a warning), or raises FileNotFoundError if
    use_latest_available is False. If the folder cannot be listed at all, fcdate
    is returned unchanged and the normal download shows the normal error.
    """
    mn = model.lower().strip()
    pattern = re.compile(rf"z_s2s_rmm_{re.escape(origin_id)}_prod_rt_(\d{{8}})00\.txt")

    def parse(name):
        match = pattern.fullmatch(name)
        return (None, match.group(1)) if match else None

    return download_S2Stc_tracks._resolve_on_server(
        RMMS, f"{mn}/real-time", fcdate, parse, (None, fcdate),
        is_candidate=lambda item: True,
        what="MJO indices", use_latest_available=use_latest_available,
    )[1]

def resolve_rf_dates(model, origin_id, rfdate, fcdate, use_latest_available=True):
    """Find which reforecast MJO file to download for one reforecast year.

    Returns (rfdate, fcdate) for the file to use: the pair asked for if it is on
    the server, otherwise the pair from the same reforecast year with the latest
    forecast date that is not after fcdate (with a warning).
    """
    mn = model.lower().strip()
    pattern = re.compile(rf"z_s2s_rmm_{re.escape(origin_id)}_prod_rf_(\d{{8}})00_(\d{{8}})\.txt")

    def parse(name):
        match = pattern.fullmatch(name)
        return (match.group(1), match.group(2)) if match else None

    return download_S2Stc_tracks._resolve_on_server(
        RMMS, f"{mn}/reforecasts", fcdate, parse, (rfdate, fcdate),
        # Only files for the reforecast year that was asked for.
        is_candidate=lambda item: item[0][:4] == rfdate[:4],
        what=f"MJO indices (year {rfdate[:4]})", use_latest_available=use_latest_available,
    )

# Changed: removed the unused 'leadtimes' parameter.
def single_MJO_fc_download(model,fcdate):
    # get origin_id
    origin_id = argument_output.output_originID(model, fcdate)

    # download single MJO forecast txt file
    MJO_fn = download_fc_MJO_txt(model,fcdate)

    # read downloaded MJO txt file.
    MJO_data = pd.read_csv(MJO_fn,skiprows=1,names=['lt','exptyp','member','RMM1','RMM2','Amplitude','Phase'],sep=r'\s+')  # Fixed: raw string; '\s' is an invalid escape.
    # remove ensemble mean from text file (LATER OPTION, ENABLE DOWNLOAD OF SOLELY ENSEMBLE MEAN?). 
    MJO_data = MJO_data[MJO_data.exptyp != 'em']
    # set index based on lead time and ensemble member. convert to xarray.
    MJO_data = MJO_data.set_index(['lt','member']).to_xarray()
    # for ECMWF, 100th member appears as '**' (in text file as well).
    if origin_id == 'ecmf':
        MJO_data = MJO_data.assign_coords(member=['100' if m == '**' else m for m in MJO_data.member.values])
    # use integers for ensemble member rather than string, and sort by ensemble number. Remove member index of 0 by adding one to values
    MJO_data = (MJO_data.assign_coords(member_num=('member', MJO_data.member.astype(int).data+1)).swap_dims({'member': 'member_num'}).drop_vars('member').rename({'member_num': 'member'}).sortby('member'))
    # drop exptyp in coordinate
    MJO_data = MJO_data.drop_vars(['exptyp'])
    # compute time coordinate and replace lead time
    MJO_data = MJO_data.assign_coords(time=('lt',[datetime.strptime(fcdate,'%Y%m%d')+timedelta(hours=float(time)) for time in MJO_data.lt.data])).swap_dims({'lt':'time'}).drop_vars('lt').sortby('time')
    # Fixed: delete the text file once it has been read; it was left on disk.
    os.remove(MJO_fn)
    return MJO_data

# Changed: removed the unused 'leadtimes' parameter.
def single_MJO_rfc_download(model,fcdate,rfdate):
    # get origin_id
    origin_id = argument_output.output_originID(model, fcdate)

    # download single MJO forecast txt file
    MJO_fn = download_rfc_MJO_txt(model,fcdate,rfdate)

    # read downloaded MJO txt file.
    MJO_data = pd.read_csv(MJO_fn,skiprows=1,names=['lt','exptyp','member','RMM1','RMM2','Amplitude','Phase'],sep=r'\s+')  # Fixed: raw string; '\s' is an invalid escape.
    # remove ensemble mean from text file (LATER OPTION, ENABLE DOWNLOAD OF SOLELY ENSEMBLE MEAN?).
    MJO_data = MJO_data[MJO_data.exptyp != 'em']
    # set index based on lead time and ensemble member. convert to xarray.
    MJO_data = MJO_data.set_index(['lt','member']).to_xarray()
    # for ECMWF, 100th member appears as '**' (in text file as well).
    if origin_id == 'ecmf':
        MJO_data = MJO_data.assign_coords(member=['100' if m == '**' else m for m in MJO_data.member.values])
    # use integers for ensemble member rather than string, and sort by ensemble number. Remove member index of 0 by adding one to values
    MJO_data = (MJO_data.assign_coords(member_num=('member', MJO_data.member.astype(int).data+1)).swap_dims({'member': 'member_num'}).drop_vars('member').rename({'member_num': 'member'}).sortby('member'))
    # drop exptyp in coordinate
    MJO_data = MJO_data.drop_vars(['exptyp'])
    # Fixed: valid times were counted from 'fcdate' (the current date), so every past
    # year was labelled with this year's dates. Keep the lead time as the dimension,
    # as gridded reforecasts do, and count valid times from the past year's date.
    # ASSUMPTION (not yet checked against a real server file): the first column of
    # the text file is hours after the past year's start date ('rfdate').
    lead_time = np.array(
        [np.timedelta64(int(hours), 'h') for hours in MJO_data.lt.data]
    ).astype('timedelta64[ns]')
    start = np.datetime64(datetime.strptime(rfdate,'%Y%m%d'), 'ns')
    MJO_data = MJO_data.assign_coords(lead_time=('lt', lead_time)).swap_dims({'lt':'lead_time'}).drop_vars('lt').sortby('lead_time')
    MJO_data = MJO_data.assign_coords(valid_time=('lead_time', start + MJO_data.lead_time.values))
    # Fixed: delete the text file once it has been read; it was left on disk.
    os.remove(MJO_fn)
    return MJO_data

def download_forecast_MJO(fcdate,model,origin_id,leadtime_hour,filename_save,fc_enslags,use_latest_available=True):
    # use_latest_available : True (default) uses the latest earlier date on the server
    # if the requested date is not there yet, and warns. False raises an error.
    used_dates = []   # Added: forecast dates really downloaded
    lag_i = 0
    all_fcs = []
    member_start = 1
    for lag in np.atleast_1d(fc_enslags):
        lag = int(lag)
        print (lag)
        # get correct leadtimes given selection of forecasts + lag
        # Changed: only the lagged forecast date is needed here; the MJO file is read in full.
        _, convert_fcdate = argument_output.output_formatted_leadtimes(leadtime_hour,fcdate,'MJO',origin_id,lag=lag,fc_enslags=fc_enslags)
    
        date_obj = datetime.strptime(convert_fcdate, "%Y-%m-%d")
        convert_fcdate = date_obj.strftime("%Y%m%d")
    
        # Added: check which date is on the server and use the latest earlier one if needed.
        convert_fcdate = resolve_fc_date(model, origin_id, convert_fcdate, use_latest_available=use_latest_available)
        if convert_fcdate in used_dates:
            continue  # two lags ended up on the same file; download it only once
        used_dates.append(convert_fcdate)

        # download MJO forecast given lagged fc date and filtered leadtimes
        # Changed: 'leadtimes' is no longer passed.
        MJO_fc = single_MJO_fc_download(model,convert_fcdate) # job to do, figure out what to do with local_destination field
    
        nmem = MJO_fc.sizes["member"]
        MJO_fc = MJO_fc.assign_coords(member=np.arange(member_start,member_start+nmem))
        all_fcs.append(MJO_fc)
        member_start += nmem
    
    combined_allens = xr.concat(all_fcs,dim='member',join='outer')
    # detect whether any nan values are present, if so, remove those times
    # Changed: to_array() is deprecated in xarray; to_dataarray() is its replacement.
    bad_times = combined_allens.time[combined_allens.to_dataarray().isnull().any(("variable", "member"))]
    if bad_times.size > 0:
        print (f'the following times {bad_times.values} contain NaN values. Most likely due to lagged ensemble use. Removing these times from forecast.')
        valid_times=~combined_allens.to_dataarray().isnull().any(("variable", "member"))
        combined_allens = combined_allens.sel(time=valid_times)
    # Added: record which dates were asked for and which were really used.
    combined_allens.attrs["requested_forecast_date"] = fcdate
    combined_allens.attrs["forecast_dates_used"] = ",".join(sorted(used_dates))
    combined_allens.to_netcdf(f"{filename_save}.nc")
    print (f'Saved MJO indices in {filename_save}')

# Changed: removed the unused 'fc_time' parameter (original times are always kept;
# use align_to_nominal_forecast_time afterwards to align lagged start dates).
def download_reforecast_MJO(fcdate,model,origin_id,leadtime_hour,filename_save,rf_enslags,rf_years,use_latest_available=True):
    '''
    Download reforecast MJO indices.

    Fixed: the output now has the same layout as gridded reforecasts, with
    dimensions (hc_init_date, lead_time, member), a 'valid_time' coordinate on
    (hc_init_date, lead_time) and a 'lag' coordinate on (hc_init_date, member).
    Previously it had (year, time, member), with 'year' unlabelled.
    'leadtime_hour' is not used: every lead time in the text file is kept.

    use_latest_available : bool
        True (default): if the reforecast file for a requested date is not on the
        server yet, use the latest earlier date that is, and warn. False: raise an error.
    '''
    all_runs = []
    used_files = set()   # Added: (rfdate, fcdate) pairs really downloaded
    # Changed: sorted, so start dates are in a predictable order.
    # Fixed: the lag can be a single number (ECMWF gives 0), which sorted() rejects.
    for lag in sorted(np.atleast_1d(rf_enslags)):
        lag = int(lag)
        print (lag)
        # convert fcdate
        lagged_fcdate = datetime.strptime(fcdate, '%Y%m%d')+timedelta(days=lag) # work out what the lagged fcdate is.
        convert_fcdate = lagged_fcdate.strftime('%Y%m%d') # convert that date to YYYYMMDD format

        rf_model_date, rfyears = argument_output.check_and_output_all_hc_arguments('MJO',origin_id,convert_fcdate,rf_years) # get the reforecast model date version plus the number of reforecast years

        for rfyear in np.atleast_1d(sorted(rfyears)):
            new_rfdate = f"{rfyear}{convert_fcdate[4:8]}"

            # Added: check which file is on the server and use the latest earlier date if needed.
            new_rfdate, file_fcdate = resolve_rf_dates(
                model, origin_id, new_rfdate, convert_fcdate, use_latest_available=use_latest_available
            )
            # Two requested dates can end up on the same file; download it only once.
            if (new_rfdate, file_fcdate) in used_files:
                print(f"Reforecast MJO indices for {file_fcdate} (year {rfyear}) were already downloaded; skipping.")
                continue
            used_files.add((new_rfdate, file_fcdate))

            # download MJO forecast given lagged fc date and filtered leadtimes
            # Changed: 'leadtimes' is no longer passed.
            MJO_rfc = single_MJO_rfc_download(model,file_fcdate,new_rfdate) # job to do, figure out what to do with local_destination field

            # Fixed: members are numbered from 0 within each start date, as in
            # merge_all_ens_hindcasts, instead of being offset by lag (which left
            # blocks of missing values).
            nmem = MJO_rfc.sizes["member"]
            MJO_rfc = MJO_rfc.assign_coords(member=np.arange(nmem))

            # Fixed: label each run with its own start date and lag.
            init_date = np.datetime64(datetime.strptime(new_rfdate,'%Y%m%d'), 'ns')
            MJO_rfc = MJO_rfc.expand_dims(hc_init_date=[init_date])
            MJO_rfc = MJO_rfc.assign_coords(
                valid_time=(("hc_init_date", "lead_time"), MJO_rfc.valid_time.values.reshape(1, -1)),
                lag=(("hc_init_date", "member"), np.full((1, nmem), lag, dtype=np.int16)),
            )
            all_runs.append(MJO_rfc)

    # Changed: one concatenation along start date replaces the nested year/lag ones.
    combined_allens = xr.concat(all_runs,dim='hc_init_date',join='outer',coords='different',compat='equals')

    # detect whether any nan values are present, if so, remove those lead times
    # Fixed: reduce over every dimension except lead_time, which gives the 1-D mask
    # needed for selection.
    has_nan = combined_allens.to_dataarray().isnull().any(("variable", "member", "hc_init_date")).values
    if has_nan.any():
        print (f'the following lead times {combined_allens.lead_time.values[has_nan]} contain NaN values. Most likely due to lagged ensemble use. Removing these lead times from reforecast.')
        combined_allens = combined_allens.isel(lead_time=~has_nan)

    # Same dimension order as gridded reforecasts.
    combined_allens = combined_allens.transpose('hc_init_date','lead_time','member')
    # Added: record which dates were asked for and which were really used.
    combined_allens.attrs["requested_forecast_date"] = fcdate
    combined_allens.attrs["forecast_dates_used"] = ",".join(sorted({fc for _, fc in used_files}))
    combined_allens.to_netcdf(f"{filename_save}.nc")
    print (f'Saved reforecast MJO indices in {filename_save}')
