# SPDX-FileCopyrightText: 2024 European Centre for Medium-Range Weather Forecasts (ECMWF)
# SPDX-License-Identifier: Apache-2.0

# script that can downloaded forecasted S2S TC tracks
# Imports grouped per PEP 8 (standard library, third party, local) and sorted.
# Removed unused: yaml.
import ftplib
import os
import re
import tarfile
import warnings
from datetime import datetime, timedelta
from pathlib import Path

import huracanpy as hpy
import numpy as np
import pandas as pd
import requests
import xarray as xr

from acacia_s2s_toolkit import argument_output

# this is for sphinx - only functions listed here will have entries in readthedocs API
__all__ = ["download_forecast_TCtracks", "download_reforecast_TCtracks"]

def safe_extract_tar(archive_path, extract_dir="."):
    archive_path = Path(archive_path)
    extract_dir = Path(extract_dir).resolve()

    with tarfile.open(archive_path) as tar:
        for member in tar.getmembers():
            member_path = (extract_dir / member.name).resolve()
            if not str(member_path).startswith(str(extract_dir) + os.sep) and member_path != extract_dir:
                raise ValueError(f"Unsafe path in tar archive: {member.name}")
        tar.extractall(path=extract_dir)

def empty_member_dataset():
    return xr.Dataset(
        data_vars={
            'track_id': ('record', np.array([], dtype='int64')),
            'time': ('record', np.array([], dtype='datetime64[ns]')),
            'lat': ('record', np.array([], dtype='float64')),
            'lon': ('record', np.array([], dtype='float64')),
            'wind': ('record', np.array([], dtype='float64')),
            'pres': ('record', np.array([], dtype='float64')),
            'lat_wind': ('record', np.array([], dtype='float64')),
            'lon_wind': ('record', np.array([], dtype='float64')),
            'basin': ('record', np.array([], dtype='U3')),
        },
        coords={
            'ens_mem': ('record', np.array([], dtype='int64')),
        }
    )

def get_s2sFTP_tokens():
    # open text file contain aux site passwords
    url = 'https://sites.ecmwf.int/ecbox/acacia_s2s_toolkit/s/api/v2/pub/files/S2Saux_user_pwrd'
    r = requests.get(url)
    r.raise_for_status()
    creds = r.json()

    return creds["user"], creds["password"]

def _open_aux_session(top_folder="TCYC"):
    """Connect and log in to the ECMWF aux server, in one of its top folders.

    top_folder : "TCYC" for cyclone tracks (default), "RMMS" for MJO indices.

    The login details are not stored in the code. They are read from a small
    public file on ECMWF's ecbox site, so ECMWF can change them without a new
    toolkit release. This call needs internet access from the machine.
    """
    # Open a connection to the ECMWF aux server (plain FTP, default port 21).
    session = ftplib.FTP('aux.ecmwf.int')
    user, pwrd = get_s2sFTP_tokens()
    session.login(user=user, passwd=pwrd)
    # Each kind of product has its own top folder; paths below are relative to it.
    session.cwd(top_folder)
    return session


def _download_from_aux(filepath, local_filename, top_folder="TCYC"):
    """Download one file from a top folder of the ECMWF aux server.

    The track and MJO downloads all use this function, so the connection and
    login code is written once.

    Parameters
    ----------
    filepath : str
        Path of the file on the server, relative to the top folder,
        e.g. "ecmwf/real-time/2026/11/TC.20261101".
    local_filename : str
        Name to save the file as, in the current working directory.
    top_folder : str
        "TCYC" (cyclone tracks, default) or "RMMS" (MJO indices).

    Returns
    -------
    str
        local_filename, so the caller can open the file.
    """
    session = _open_aux_session(top_folder)

    # Copy the file from the server to disk. "wb" means write in binary mode,
    # because the files must not be altered. retrbinary sends each block of
    # bytes it receives to f.write.
    # If the file is not on the server this raises ftplib.error_perm
    # ("550 No such file or directory"). FTP names are case sensitive, so
    # filepath must match the server's names exactly, including lower case.
    try:
        with open(local_filename, 'wb') as f:
            session.retrbinary(f"RETR {filepath}", f.write)
    except Exception:
        # Fixed: opening the local file creates it, so a failed download left an
        # empty file behind. Remove it before passing the error on.
        if os.path.exists(local_filename):
            os.remove(local_filename)
        raise
    finally:
        # Close the connection politely, even after an error.
        try:
            session.quit()
        except ftplib.all_errors:
            pass

    print(f"File '{filepath}' has been downloaded.")
    return local_filename


def _list_aux_dir(folder, top_folder="TCYC"):
    """List the file names in one folder of a top folder on the aux server.

    Returns an empty list if the folder does not exist or cannot be listed for
    any reason (no internet, login refused, empty folder). This is only a check
    made before downloading; an empty answer means "unknown", so the requested
    date is then used unchanged and the normal download shows the normal error.
    """
    try:
        session = _open_aux_session(top_folder)
    except Exception:
        return []
    try:
        # nlst gives the names; some servers return full paths, so keep the last part.
        return [name.split("/")[-1] for name in session.nlst(folder)]
    except ftplib.all_errors:
        return []  # e.g. "550 No files found" for an empty or missing folder
    finally:
        try:
            session.quit()
        except ftplib.all_errors:
            pass


def _month_folders_back(yyyymmdd, months=4):
    """Return (year, month) strings for the month of the date and the ones before it.

    "20261201" -> [("2026", "12"), ("2026", "11"), ("2026", "10"), ("2026", "09")]
    """
    year, month = int(yyyymmdd[:4]), int(yyyymmdd[4:6])
    folders = []
    for _ in range(months):
        folders.append((f"{year:04d}", f"{month:02d}"))
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return folders


def _announce_fallback(what, requested, used):
    """Tell the user that an earlier date was downloaded instead of the one asked for."""
    warnings.warn(
        f"{what} for {requested} are not on the ECMWF server (yet). "
        f"Downloading the latest available date, {used}, instead. "
        f"Values in the file are from the {used} run. "
        f"Set use_latest_available=False to get an error instead.",
        UserWarning,
        stacklevel=4,
    )


def _resolve_on_server(top_folder, base_folder, requested_fcdate, parse, requested_item,
                       is_candidate, what, use_latest_available):
    """Find which file to download: the one asked for, or the latest earlier one.

    Shared by the cyclone track and MJO downloads, which differ only in file names.

    top_folder       : "TCYC" or "RMMS"
    base_folder      : folder above the year folders, e.g. "ecmwf/real-time"
    requested_fcdate : forecast date asked for, "yyyymmdd"
    parse            : function turning a file name into (rfdate, fcdate), or None
                       if the name is not a product file. rfdate is None for forecasts.
    requested_item   : the (rfdate, fcdate) pair asked for
    is_candidate     : function saying whether a pair may be used instead
                       (for reforecasts: same reforecast year)
    what             : words for messages, e.g. "Forecast tracks"

    Returns the (rfdate, fcdate) pair to use. If the folders cannot be listed,
    returns requested_item unchanged.
    """
    seen_any_file = False
    # Search the month of the requested date first, then earlier months, and
    # stop at the first month that has something we can use.
    for year, month in _month_folders_back(requested_fcdate):
        names = _list_aux_dir(f"{base_folder}/{year}/{month}", top_folder=top_folder)
        items = [item for item in map(parse, names) if item is not None]
        # Any product file shows the listing works, whatever its date or year.
        seen_any_file = seen_any_file or bool(items)
        candidates = [item for item in items if is_candidate(item)]
        if requested_item in candidates:
            return requested_item
        # Not after the requested date (yyyymmdd strings sort in date order),
        # sorted by forecast date (second item) so the latest is last.
        earlier = sorted((i for i in candidates if i[1] <= requested_fcdate), key=lambda i: i[1])
        if earlier:
            latest = earlier[-1]
            if not use_latest_available:
                raise FileNotFoundError(
                    f"{what} for {requested_fcdate} are not on the ECMWF server. "
                    f"The latest available date is {latest[1]}."
                )
            _announce_fallback(what, requested_fcdate, latest[1])
            return latest
    if seen_any_file:
        raise FileNotFoundError(
            f"No {what} files on or before {requested_fcdate} were found on the ECMWF server."
        )
    return requested_item  # folders could not be listed: try the requested date as before


def resolve_fc_date(model, fcdate, use_latest_available=True):
    """Find which forecast date to download from the real-time folder.

    Returns fcdate itself if its file is on the server. Otherwise returns the
    latest earlier date that is (with a warning), or raises FileNotFoundError if
    use_latest_available is False. If the folder cannot be listed at all, fcdate
    is returned unchanged and the normal download shows the normal error.
    """
    mn = model.lower().strip()

    def parse(name):
        # Real-time files are called TC.<yyyymmdd>; ignore anything else.
        return (None, name[3:]) if re.fullmatch(r"TC\.\d{8}", name) else None

    return _resolve_on_server(
        "TCYC", f"{mn}/real-time", fcdate, parse, (None, fcdate),
        is_candidate=lambda item: True,
        what="Forecast tracks", use_latest_available=use_latest_available,
    )[1]


def resolve_rf_dates(model, rfdate, fcdate, use_latest_available=True):
    """Find which reforecast file to download for one reforecast year.

    rfdate : reforecast date in the past year, e.g. "20231129"
    fcdate : forecast date it belongs to, e.g. "20261129"

    Returns (rfdate, fcdate) for the file to use: the pair asked for if it is on
    the server, otherwise the pair from the same reforecast year with the latest
    forecast date that is not after fcdate (with a warning).
    """
    mn = model.lower().strip()

    def parse(name):
        # Reforecast files are called TC.<model>.<rfdate>.<fcdate>.
        match = re.fullmatch(rf"TC\.{re.escape(mn)}\.(\d{{8}})\.(\d{{8}})", name)
        return (match.group(1), match.group(2)) if match else None

    return _resolve_on_server(
        "TCYC", f"{mn}/reforecasts", fcdate, parse, (rfdate, fcdate),
        # Only files for the reforecast year that was asked for.
        is_candidate=lambda item: item[0][:4] == rfdate[:4],
        what=f"Reforecast tracks (year {rfdate[:4]})", use_latest_available=use_latest_available,
    )


def load_fc_tracks(model, fcdate):
    """Download the real-time forecast track file for one forecast date.

    Parameters
    ----------
    model : str
        Forecast system name, e.g. "ECMWF". Any capitalisation is accepted.
    fcdate : str
        Forecast date as "yyyymmdd", e.g. "20261101".

    Server layout:  <model>/real-time/<yyyy>/<mm>/TC.<fcdate>
    There is one file per forecast date and it holds all ensemble members.
    """
    # The server's folder names are lower case, so convert the model name.
    # strip() removes any stray spaces.
    mn = model.lower().strip()

    # File name on the server. The real-time files carry only the date,
    # not the model name.
    TC_fn = f"TC.{fcdate}"

    # Files are grouped in folders by year (first 4 characters of the date)
    # and month (characters 5 and 6).
    filepath = f"{mn}/real-time/{fcdate[:4]}/{fcdate[4:6]}/{TC_fn}"

    # Download it and save it under the same name as on the server.
    return _download_from_aux(filepath, TC_fn)


def load_rffc_tracks(model, rfdate, fcdate):
    """Download the reforecast track file for one reforecast date and year.

    A reforecast is the same forecast system run for the same time of year in
    past years, so each file is identified by two dates.

    Parameters
    ----------
    model : str
        Forecast system name, e.g. "ECMWF". Any capitalisation is accepted.
    rfdate : str
        Date of the reforecast run in the past year, "yyyymmdd",
        e.g. "20231121".
    fcdate : str
        Date of the forecast it belongs to, in the forecast year, "yyyymmdd",
        e.g. "20261121".

    Server layout:  <model>/reforecasts/<yyyy>/<mm>/TC.<model>.<rfdate>.<fcdate>
    The year and month in the folder come from fcdate, not rfdate. Only dates
    that ECMWF has already published exist on the server.
    """
    # Lower-case model name, used in both the folder and the file name.
    mn = model.lower().strip()

    # Fixed: the server file names use the lower-case model name
    # (TC.ecmwf.<rfdate>.<fcdate>). FTP names are case sensitive, so the
    # capitalised name "TC.ECMWF..." gave "550 No such file".
    TC_fn = f"TC.{mn}.{rfdate}.{fcdate}"

    # Folder by the year and month of fcdate (the forecast date).
    filepath = f"{mn}/reforecasts/{fcdate[:4]}/{fcdate[4:6]}/{TC_fn}"

    # Download it and save it under the same name as on the server.
    return _download_from_aux(filepath, TC_fn)


def download_reforecast_TCtracks(fcdate,model,origin_id,leadtime_hour,filename_save,rf_enslags,rf_years,fc_time,use_latest_available=True):
    '''
    Downloads tracked TCs within reforecasts

    use_latest_available : bool
        True (default): if the reforecast files for a requested date are not on the
        server yet, use the latest earlier date that is, and warn. False: raise an error.
    '''
    # Added: dates of the files really downloaded, so repeats can be skipped and
    # the dates recorded in the output file.
    used_files = set()
    # extract multiple ens lags
    lag_i = 0
    all_fcs = []
    # Fixed: the lag can be a single number (ECMWF gives 0), which sorted() rejects.
    for lag in sorted(np.atleast_1d(rf_enslags)):
        lag = int(lag)
        # convert fcdate
        lagged_fcdate = datetime.strptime(fcdate, '%Y%m%d')+timedelta(days=lag) # work out what the lagged fcdate is.
        convert_fcdate = lagged_fcdate.strftime('%Y%m%d') # convert that date to YYYYMMDD format

        rf_model_date, rfyears = argument_output.check_and_output_all_hc_arguments('TC_TRACKS',origin_id,convert_fcdate,rf_years) # get the reforecast model date version plus the number of reforecast years

        all_rfyrs = []

        # loop across rf_years
        for rfyear in np.atleast_1d(sorted(rfyears)):
            new_rfdate = f"{rfyear}{convert_fcdate[4:8]}" # label yyyymmdd

            # Added: check which date is on the server. Only models whose reforecasts
            # are made on the fly (rf_model_date equals the forecast date) can fall
            # back to an earlier date; a fixed reforecast model date never changes.
            can_fall_back = use_latest_available and rf_model_date == convert_fcdate
            new_rfdate, file_fcdate = resolve_rf_dates(
                model, new_rfdate, rf_model_date, use_latest_available=can_fall_back
            )
            if file_fcdate != rf_model_date:
                # The date changed, so the files inside the archive carry the new date.
                lag_fcdate = file_fcdate
            else:
                lag_fcdate = convert_fcdate
            # Two requested dates can end up on the same file; download it only once.
            if (new_rfdate, file_fcdate) in used_files:
                print(f"Reforecast tracks for {file_fcdate} (year {rfyear}) were already downloaded; skipping.")
                continue
            used_files.add((new_rfdate, file_fcdate))

            fn = load_rffc_tracks(model,new_rfdate,file_fcdate) # load in forecast TC track file from Frederic's FTP site

            # untar the file. will give all ensemble members. for ECMWF 101.
            safe_extract_tar(fn)

            short_name = origin_id  # need to get short name. add to look-up file
            num_pert_hcs = argument_output.get_single_parameter(origin_id,lag_fcdate,'rfNumEns')+1

            # loop through all basins
            basins = ['atl','aus','cnp','enp','nin','sin','spc','wnp']

            for num in range(num_pert_hcs):
                # untar first ens mem
                safe_extract_tar(f"{short_name}.{lag_fcdate}.{new_rfdate}.{num}")

                all_storms = []

                # loop through basins and read files
                for basin in basins:
                    # open up single basin file
                    with open(basin, "r") as f:
                        lines = f.readlines()

                    if len(lines) > 1:
                        storms = hpy.load(basin,source='ecmwf')
                        if basin == 'sin' or basin == 'spc' or basin == 'aus':
                            storms['lat'] = storms['lat']*-1.0 # convert to SH latitudes
                        n = storms.sizes['record']
                        # add dimension with basin
                        storms = storms.assign_coords(basin=('record', np.repeat(basin, n)))

                        all_storms.append(storms)

                # concatenate along the existing 'record' axis
                if not all_storms: # np storms exist so skip this member
                    combined = xr.Dataset().assign_coords(record=[])
                else:
                    combined = xr.concat(
                        all_storms,
                        dim='record',
                        join='outer',                       # allow variables that may be missing in some basins
                        combine_attrs='drop_conflicts'      # avoid attribute conflicts
                    )

                if 'basin' in combined.coords:
                    combined = combined.reset_coords('basin')

                # enforce a consistent variable ordering
                desired_vars = ['track_id','time','lat','lon','wind','pres','lat_wind','lon_wind','basin']
                available = [v for v in desired_vars if v in combined.variables]
                combined = combined[available]

                # Skip if empty
                if 'record' not in combined.sizes or combined.sizes['record'] == 0:
                    # empty dataset for this ensemble member
                    combined = empty_member_dataset()
                    # Fixed: this was appended to all_fcs instead of all_rfyrs, so if no
                    # member had a storm there was nothing to concatenate and it crashed.
                    all_rfyrs.append(combined)
                    # Fixed: remove the extracted file before skipping to the next member.
                    os.remove(f"{short_name}.{lag_fcdate}.{new_rfdate}.{num}")
                    continue

                n = combined.sizes['record']
                lagged_ens_num = num+(num_pert_hcs*lag_i)+1 # create a new ensemble number based on lag*num_ens_mem
                combined = combined.assign_coords(ens_mem=('record', np.repeat(lagged_ens_num, n)))

                # select TCs within chosen leadtimes
                # using requested leadtime_hour and fcdate, only keep storms on requested valid times
                t0 = datetime.strptime(new_rfdate, "%Y%m%d")
                valid_dates = [t0 + timedelta(hours=int(h)) for h in leadtime_hour]

                # make same version
                valid_np = np.array(valid_dates, dtype='datetime64[ns]')
                times_np = combined['time'].values.astype('datetime64[ns]')

                # mask
                mask = np.isin(times_np, valid_np)

                # Subset  
                combined = combined.isel(record=mask)
                all_rfyrs.append(combined)

                # remove extracted file
                os.remove(f"{short_name}.{lag_fcdate}.{new_rfdate}.{num}")
            os.remove(f"{fn}") # plus remove original tar file downloaded
        # Added: every year was a repeat of an earlier lag, so there is nothing new.
        if not all_rfyrs:
            continue
        # concentnate all rfs
        combined_allrfs = xr.concat(
                  all_rfyrs,
            dim='record',
            join='outer',                       # allow variables that may be missing in some basins
            combine_attrs='drop_conflicts'      # avoid attribute conflicts
        )
        if fc_time==True:
            combined_allrfs['time'] = combined_allrfs['time']-pd.Timedelta(days=lag)

        all_fcs.append(combined_allrfs) # append to all_fcs array 

        lag_i = lag_i + 1

    # concatenate along the existing 'record' axis
    combined_allens = xr.concat(
            all_fcs,
            dim='record',
            join='outer',                       # allow variables that may be missing in some basins
            combine_attrs='drop_conflicts'      # avoid attribute conflicts
        )

    combined_allens = combined_allens.reset_coords('ens_mem')
    combined_allens = combined_allens[['track_id', 'time', 'lat', 'lon', 'wind', 'pres', 'lat_wind', 'lon_wind', 'basin','ens_mem']]

    vars_to_drop = ['lat_wind','lon_wind']
    combined_allens = combined_allens.drop_vars([v for v in vars_to_drop if v in combined_allens.variables])

    # using the combined_allens xarray, select TCs within chosen leadtimes
    print (combined_allens)

    # Added: record which dates were asked for and which were really used, so the
    # file is not mistaken for the requested date when an earlier one was used.
    combined_allens.attrs["requested_forecast_date"] = fcdate
    combined_allens.attrs["forecast_dates_used"] = ",".join(sorted({fc for _, fc in used_files}))

    combined_allens.to_netcdf(f"{filename_save}.nc")

    print(f"downloaded reforecast TC tracks for {num_pert_hcs*lag_i} ensemble members for rf_years {rfyears}, model {model} at fc_date {fcdate}. Saved as netcdf output under filename, {filename_save}")

    # then will need to remove basin files from last ensemble member
    for basin in basins:
        os.remove(f"{basin}")

def download_forecast_TCtracks(fcdate,model,origin_id,leadtime_hour,filename_save,fc_enslags,use_latest_available=True):
    # use_latest_available : True (default) uses the latest earlier date on the server
    # if the requested date is not there yet, and warns. False raises an error.
    used_dates = []         # Added: forecast dates really downloaded
    fell_back = False       # Added: True if any date differs from the one requested
    # extract multiple ens lags
    lag_i = 0
    all_fcs = []
    # Fixed: the lag can be a single number (ECMWF gives 0), which sorted() rejects.
    for lag in sorted(np.atleast_1d(fc_enslags)):
        lag = int(lag)
        print (lag)
        leadtimes, convert_fcdate = argument_output.output_formatted_leadtimes(leadtime_hour,fcdate,'TC_TRACKS',origin_id,lag=lag,fc_enslags=fc_enslags)

        print (leadtimes)

        date_obj = datetime.strptime(convert_fcdate, "%Y-%m-%d")
        convert_fcdate = date_obj.strftime("%Y%m%d")

        # Added: check which date is on the server and use the latest earlier one if needed.
        requested_lag_date = convert_fcdate
        convert_fcdate = resolve_fc_date(model, convert_fcdate, use_latest_available=use_latest_available)
        fell_back = fell_back or convert_fcdate != requested_lag_date
        if convert_fcdate in used_dates:
            continue  # two lags ended up on the same file; download it only once
        used_dates.append(convert_fcdate)

        fn = load_fc_tracks(model,convert_fcdate) # load in forecast TC track file from Frederic's FTP site
        
        # untar the file. will give all ensemble members. for ECMWF 101.
        safe_extract_tar(fn)
        
        short_name = origin_id  # need to get short name. add to look-up file
        num_ens_mems = argument_output.get_single_parameter(origin_id,convert_fcdate,'fcNumEns')+1
        
        # loop through all basins
        basins = ['atl','aus','cnp','enp','nin','sin','spc','wnp']
        
        for num in range(num_ens_mems):
            # untar first ens mem
            safe_extract_tar(f"{short_name}.{convert_fcdate}.{num}")
            
            all_storms = []
            
            # loop through basins and read files
            for basin in basins:
                # open up single basin file
                with open(basin, "r") as f:
                    lines = f.readlines()
            
                if len(lines) > 1:
                    storms = hpy.load(basin,source='ecmwf')
                    if basin == 'sin' or basin == 'spc' or basin == 'aus':
                        storms['lat'] = storms['lat']*-1.0 # convert to SH latitudes
                    n = storms.sizes['record']
                    # add dimension with basin
                    storms = storms.assign_coords(basin=('record', np.repeat(basin, n)))
            
                    all_storms.append(storms)
            
            # concatenate along the existing 'record' axis
            if not all_storms: # np storms exist so skip this member
                combined = xr.Dataset().assign_coords(record=[])
            else:
                combined = xr.concat(
                    all_storms,
                    dim='record',
                    join='outer',                       # allow variables that may be missing in some basins
                    combine_attrs='drop_conflicts'      # avoid attribute conflicts
                )
            
            if 'basin' in combined.coords:
                combined = combined.reset_coords('basin')
            
            # enforce a consistent variable ordering
            desired_vars = ['track_id','time','lat','lon','wind','pres','lat_wind','lon_wind','basin']
            available = [v for v in desired_vars if v in combined.variables]
            combined = combined[available]
            
            # Skip if empty
            if 'record' not in combined.sizes or combined.sizes['record'] == 0:
                # empty dataset for this ensemble member
                combined = empty_member_dataset()
                all_fcs.append(combined)
                # Fixed: remove the extracted file before skipping; it was left on disk.
                os.remove(f"{short_name}.{convert_fcdate}.{num}")
                continue

            n = combined.sizes['record']
            lagged_ens_num = num+(num_ens_mems*lag_i)+1 # create a new ensemble number based on lag*num_ens_mem
            combined = combined.assign_coords(ens_mem=('record', np.repeat(lagged_ens_num, n)))
        
            all_fcs.append(combined)
        
            # remove extracted file
            os.remove(f"{short_name}.{convert_fcdate}.{num}")
        lag_i = lag_i + 1

    # concatenate along the existing 'record' axis
    combined_allens = xr.concat(
            all_fcs,
            dim='record',
            join='outer',                       # allow variables that may be missing in some basins
            combine_attrs='drop_conflicts'      # avoid attribute conflicts
        )
    
    combined_allens = combined_allens.reset_coords('ens_mem')
    combined_allens = combined_allens[['track_id', 'time', 'lat', 'lon', 'wind', 'pres', 'lat_wind', 'lon_wind', 'basin','ens_mem']]
    
    vars_to_drop = ['lat_wind','lon_wind']
    combined_allens = combined_allens.drop_vars([v for v in vars_to_drop if v in combined_allens.variables])

    # using the combined_allens xarray, select TCs within chosen leadtimes
    print (combined_allens)

    # using requested leadtime_hour and fcdate, only keep storms on requested valid times
    # Changed: if an earlier date was used, the lead times count from that date.
    t0 = datetime.strptime(min(used_dates) if fell_back else fcdate, "%Y%m%d")
    valid_dates = [t0 + timedelta(hours=int(h)) for h in leadtime_hour]

    # make same version
    valid_np = np.array(valid_dates, dtype='datetime64[ns]')
    times_np = combined_allens['time'].values.astype('datetime64[ns]')

    # mask
    mask = np.isin(times_np, valid_np)

    # Subset  
    combined_allens = combined_allens.isel(record=mask)

    # Added: record which dates were asked for and which were really used.
    combined_allens.attrs["requested_forecast_date"] = fcdate
    combined_allens.attrs["forecast_dates_used"] = ",".join(sorted(used_dates))

    combined_allens.to_netcdf(f"{filename_save}.nc")
    
    print(f"downloaded TC tracks for {num_ens_mems*lag_i} ensemble members for model {model} at fc_date {fcdate}. Saved as netcdf output under filename, {filename_save}")

    # then will need to remove basin files from last ensemble member
    for basin in basins:
        os.remove(f"{basin}")
    os.remove(f"{fn}") # plus remove original tar file downloaded
