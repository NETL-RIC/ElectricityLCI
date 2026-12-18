#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# utils.py
#
##############################################################################
# REQUIRED MODULES
##############################################################################
import datetime
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
import zipfile

import requests
import pandas as pd

from electricitylci.globals import paths
from electricitylci.globals import data_dir
from electricitylci.globals import output_dir
from electricitylci.globals import API_SLEEP
from electricitylci.globals import CAM_API_URL
from electricitylci.globals import NREL_REC_URL
from electricitylci.globals import COAL_BASIN_CODES
import electricitylci.PhysicalQuantities as pq


##############################################################################
# MODULE DOCUMENTATION
##############################################################################
__doc__ = """Small utility functions for use throughout the repository.

Last updated:
    2026-12-15

Changelog:
    -   [26.12.15]: Introduce unit factors and convert factor method
    -   [26.12.08]: Incorporate read_spreadsheet_ml fix (Iss230)
    -   [26.11.24]: New BA abbr list getter
    -   [26.11.18]: Fix the return in a finally block
    -   [26.03.26]: Fix long subfolder paths in archive background data
    -   [26.03.17]: Update stewi inventory years
    -   [26.02.10]: New filter out zero helper function
    -   [26.01.28]: Allow resetting log levels
    -   [25.12.12]: Add NREL REC data handler
    -   [25.08.27]: Update archive EPA CAMS method
    -   [25.08.13]: Move check API utility function here
    -   [25.08.01]: Read line from file helper method
    -   [25.06.11]: Create background data archive method
    -   [25.06.11]: Hotfix facilitymatcher global paths
    -   [25.05.08]: Make EIA930 reference table an offline file
    -   [25.01.23]: Add logger utility methods
    -   [25.01.14]: Add StEWI inventories of interest method
    -   [24.10.09]: Update find file in folder to not crash
    -   [24.08.05]: Create new BA code getter w/ FERC mapping
    -   TODO: update create_ba_region_map to link with new BA code getter
    -   TODO: create a "wipe clean" method to remove all downloaded data
        within the electricitylci folder.
"""
__all__ = [
    "archive_epa_cams",
    "check_api",
    "check_output_dir",
    "clean_data_store",
    "convert_factor",
    "create_ba_region_map",
    "decode_str",
    "download",
    "download_unzip",
    "fill_default_provider_uuids",
    "filter_out_zero",
    "find_file_in_folder",
    "find_upstream_location",
    "find_worksheet_header_row",
    "get_ba_abbr_list",
    "get_ba_map",
    "get_logger",
    "get_nrel_rec",
    "get_stewi_invent_years",
    "join_with_underscore",
    "linear_search",
    "make_valid_version_num",
    "map_ba_codes",
    "next_month",
    "read_line_from_file",
    "read_ba_codes",
    "read_from_api",
    "read_json",
    "read_log_file",
    "read_spreadsheet_ml",
    "rollover_logger",
    "set_dir",
    "write_csv_to_output",
]

##############################################################################
# GLOBALS
##############################################################################
UNIT_FACTORS = {
    ("Btu", "W*h"): float(pq.convert(1.0, 'Btu', 'W*h')),
    ("mi", "km"): float(pq.convert(1.0, 'mi', 'km')),
    ("short_ton", "kg"): float(pq.convert(1.0, 'short_ton', 'kg')),
    ("short_ton", "lb"): float(pq.convert(1.0, 'short_ton', 'lb')),
    ("lb", "kg"): float(pq.convert(1.0, 'lb', 'kg')),
    ("MMBtu", "MJ"): float(pq.convert(1.0, 'MMBtu', 'MJ')),
    ("gal", "liter"): float(pq.convert(1.0, 'gal', 'l')),
    ("MWh", "MMBtu"): float(pq.convert(1.0, 'MWh', 'MMBtu')),
    ("short_ton*mi", "kg*km"): float(pq.convert(1.0, 'short_ton*mi', 'kg*km')),
}
'''dict : Pre-evaluated unit conversions used throughout eLCI.'''


##############################################################################
# FUNCTIONS
##############################################################################
def _build_data_store(data_file_types=None, skip_dirs=None):
    """Create a dictionary of files and folders for the data providers
    of ElectricityLCI, including stewi, stewicombo, facilitymatcher, and
    fedelemflowlist.

    Parameters
    ----------
    data_file_types : list, optional
        A list of data file type extensions (e.g., '.txt'), by default None
    skip_dirs : list, optional
        A list of directory names to skip (not paths), by default None

    Returns
    -------
    dict
        A dictionary of data stores for each data provider. Each key has
        a dictionary with three sub-keys: 'path', 'dirs', and 'files',
        where 'path' is the location of the data store, 'dirs' is a list of
        sub-folders within the data store (may be empty if not sub-dirs),
        and 'files' is a list of data files matching the given data file
        types (if None, then all files are matched).

    Examples
    --------
    >>> ds = _build_data_store()
    >>> for k in ds.keys():
    ...     print(k, ds[k]['path'])
    """
    ds = _init_data_store()

    for cur_elem in ds.keys():
        cur_path = ds[cur_elem]['path']
        cur_files, cur_folders = _get_non_hidden(
            cur_path, skip_dirs, data_file_types
        )
        for my_folder in cur_folders:
            ds[cur_elem]['dirs'].append(my_folder)
        for my_file in cur_files:
            ds[cur_elem]['files'].append(my_file)

    return ds


def _find_empty_dirs(filepath):
    """Search for empty sub-folders in the given file path.

    Parameters
    ----------
    filepath : str
        An existing directory path.

    Returns
    -------
    list
        A list of folder paths that are empty (contain no files or folders).
    """
    # Find empty directories
    empty_dirs = []
    for root, subdirs, files in os.walk(filepath):
        if len(subdirs) == 0 and len(files) == 0:
            empty_dirs.append(root)

    return empty_dirs


def _get_non_hidden(root_dir,
                    skip_folders=None,
                    file_exts=None,
                    root_only=False):
    """Walk through a directory and its subdirectories, yielding only
    non-hidden files.

    Parameters
    ----------
    root_dir : str
        An existing folder path to walk through.
    skip_folders : list, optional
        List of folder names to skip. Defaults to none.
    file_exts : list, optional
        List of file extensions to include. Defaults to none.
    root_only : bool, optional
        Whether to stop at the root-directory level.
        If false, will search subfolders.
        Defaults to false.

    Returns
    -------
    tuple
        A tuple of length two:

        - list, list of file paths
        - list, list of subfolder paths
    """
    files = []
    folders = []

    if skip_folders is None:
        skip_folders = []
    if file_exts is None:
        file_exts = []

    for dirpath, dirnames, filenames in os.walk(root_dir):
        # Filter hidden folders and skip folders
        dirnames[:] = [
            d for d in dirnames if not d.startswith('.') and
                d not in skip_folders
        ]

        for filename in filenames:
            # Filter hidden files
            if not filename.startswith('.'):
                # Return only preferred file types (if requested)
                if file_exts:
                    if any(filename.endswith(ext) for ext in file_exts):
                        files.append(os.path.join(dirpath, filename))
                else:
                    files.append(os.path.join(dirpath, filename))

        if root_only:
            break

        for dirname in dirnames:
            folders.append(os.path.join(dirpath, dirname))

    return files, folders


def _init_data_store():
    """Initialize an empty data store dictionary for data providers in
    ElectricityLCI.

    Returns
    -------
    dict
        An empty dictionary of data stores for each data provider.
        The dictionary has a key for each provider and the value of each
        key is a dictionary with three sub-keys: 'path', 'dirs', and 'files',
        where 'path' is the location of the data store, 'dirs' is an empty
        list, and 'files' is an empty list.
    """
    from electricitylci.globals import paths
    import stewi           # stewi.paths.local_path
    import stewicombo      # stewicombo.globals.path.local_path
    import fedelemflowlist # fedelemflowlist.globals.fedefl_path.local_path
    import facilitymatcher as fm  # fm.globals.paths.local_path

    data_store = {
        'electricitylci': {
            'path': '',
            'dirs': [],
            'files': [],
        },
        'stewi': {
            'path': '',
            'dirs': [],
            'files': [],
        },
        'stewicombo': {
            'path': '',
            'dirs': [],
            'files': [],
        },
        'facilitymatcher': {
            'path': '',
            'dirs': [],
            'files': [],
        },
        'fedelemflowlist': {
            'path': '',
            'dirs': [],
            'files': [],
        },
    }

    try:
        elci_path = str(paths.local_path)
    except:
        logging.warning("No eLCI data store folder!")
        del data_store["electricitylci"]
    else:
        data_store["electricitylci"]['path'] = elci_path

    try:
        stewi_path = str(stewi.paths.local_path)
    except:
        logging.warning("Failed to get stewi data store directory!")
        del data_store["stewi"]
    else:
        data_store["stewi"]['path'] = stewi_path

    try:
        combo_path = str(stewicombo.globals.paths.local_path)
    except:
        logging.warning("Failed to find stewicombo data store!")
        del data_store["stewicombo"]
    else:
        data_store['stewicombo']['path'] = combo_path

    try:
        fm_path = str(fm.globals.paths.local_path)
    except:
        logging.warning("Failed to find facilitymatcher data store!")
        del data_store['facilitymatcher']
    else:
        data_store['facilitymatcher']['path'] = fm_path

    try:
        fedefl_path = str(fedelemflowlist.globals.fedefl_path.local_path)
    except:
        logging.warning("Failed to find fedelemflowlist data store directory!")
        del data_store["fedelemflowlist"]
    else:
        data_store["fedelemflowlist"]['path'] = fedefl_path

    return data_store


def _process_folders(filepath):
    """A helper method for deleting empty folders from a computer.

    Parameters
    ----------
    filepath : str
        A folder in which to remove empty sub-folders from.
    """
    empty_dirs = _find_empty_dirs(filepath)
    while len(empty_dirs) > 0:
        for my_dir in empty_dirs:
            os.rmdir(my_dir)
            logging.info("Deleted: %s" % my_dir)
        empty_dirs = _find_empty_dirs(filepath)


def _process_files(filelist, to_filter=False, filter_txt="n/a"):
    """Delete files from a file list that match a year filter.

    Parameters
    ----------
    filelist : list
        A list of data file paths.
    to_filter : bool, optional
        Whether to filter file paths by text, by default False
    filter_txt : str, optional
        The string to search if filtering, by default "n/a"

    Examples
    --------
    >>> my_list = ["file-2020.txt", "file-2021.txt", "file-2022.txt"]
    >>> _process_files(my_list, True, '2020')
    Deleted file-2020.txt
    """
    if not isinstance(filter_txt, str):
        filter_txt = str(filter_txt)

    for f in filelist:
        if not os.path.isfile(f):
            logging.warning("File, '%s', does not exist!" % f)
        else:
            msg = "Deleted: " + str(f)
            if to_filter and filter_txt in f:
                if not os.remove(f):
                    logging.info(msg)
            elif not to_filter:
                if not os.remove(f):
                    logging.info(msg)


def archive_background_data(save_folder="background"):
    """Create archives of eLCI data stores.

    Archives are stored in the outputs directory in the subfolder provided
    as ZIP files. Sub-folders in data stores are archived separately.
    For example, stewi.zip contains the JSON files, while stewi.facility.zip
    is the 'facility' sub-folder of stewi data store that stores the parquet
    files. Extract each zip file and drag-and-drop subfolder to their
    appropriate root folders to recreate the data stores.

    Parameters
    ----------
    save_folder : str, optional
        The folder name to create in the electricitylci output directory to
        store the archives, by default "background"

    Examples
    --------
    >>> from electricitylci.utils import archive_background_data
    >>> archive_background()
    """
    ds = _init_data_store()
    to_skip = ['archive', 'hidden', 'output']
    output_path = os.path.join(output_dir, save_folder)
    check_output_dir(output_path)

    # For each datastore (i.e., `cur_elem`), archive files at the root level
    # and separate archives for each subfolder.
    for cur_elem in ds.keys():
        cur_path = ds[cur_elem]['path']

        # Archive root-directly level files into a ZIP (e.g., stewi.zip)
        root_files, _ = _get_non_hidden(
            root_dir=cur_path,
            skip_folders=to_skip,
            root_only=True
        )
        if root_files:
            root_zip_name = os.path.basename(cur_path)
            root_zip_name += ".zip"
            root_zip_path = os.path.join(output_path, root_zip_name)

            with zipfile.ZipFile(root_zip_path, 'w', zipfile.ZIP_DEFLATED) as z:
                for filepath in root_files:
                    # Manually add the root_dir folder to archive name;
                    # overrides default behavior for single-file archives.
                    arcname = os.path.join(
                        os.path.basename(cur_path),
                        os.path.basename(filepath)
                    )
                    z.write(filepath, arcname)

            logging.info("Wrote archive to %s" % root_zip_path)

        # Archive subfolder files into own ZIP (e.g., stewi.flowbyfacility.zip)
        _, sub_folders = _get_non_hidden(cur_path, to_skip)
        for sub_folder in sub_folders:
            # This is the folder name from ds.keys().
            sub_zip_name = os.path.basename(cur_path)
            # This is the sub-folder node we are archiving.
            sub_name = os.path.basename(sub_folder)

            # Replace the upstream path with just the current folder
            sub_zip_name = sub_folder.replace(cur_path, sub_zip_name)

            # Replace folder sep with dot
            sub_zip_name = sub_zip_name.replace(os.path.sep, ".")

            # Name as .zip file and locate it in outputs
            sub_zip_name += ".zip"
            sub_zip_path = os.path.join(output_path, sub_zip_name)

            # BUG: this fails to parse sub-sub and sub-sub-sub folder files;
            # they all show up in the sub zip file. [26.03.27; TWD]
            # Consider a loop with root=true until all files are accounted for.
            sub_files, _ = _get_non_hidden(sub_folder, to_skip)
            with zipfile.ZipFile(sub_zip_path, 'w', zipfile.ZIP_DEFLATED) as z:
                for filepath in sub_files:
                    # NOTE: does not include root-dir, so it's easy to drag
                    # and drop into the folder to rebuild the data stores.
                    arcname = os.path.join(
                        sub_name,
                        os.path.basename(filepath)
                    )
                    z.write(filepath, arcname)

            logging.info("Wrote archive to %s" % sub_zip_path)


def archive_epa_cams(year, api_key="", period="daily", time_out=60):
    """Helper function to archive EPA's annual, daily and hourly CEMS data.

    Parameters
    ----------
    year : int
        The year to process (e.g., 2022). It does one year at a time.
    api_key : str, optional
        Your personal EPA CAMPD API key (prompt for input if not provided), by default ""
    period : str, optional
        One of three time periods to archive (options include: 'annual', 'daily' and 'hourly'), by default "daily"
    time_out : int, optional
        The timeout (in seconds) to wait for an API response.
        API may take longer to respond for 'hourly' than for 'annual' requests.

    Raises
    ------
    ValueError
        If the time period provided is not one of the valid options

    Notes
    -----
    Test the API out `here <https://campd.epa.gov/data/custom-data-download>`_

    Examples
    --------
    >>> from electricitylci.utils import *
    >>> log = get_logger(True, False)
    >>> api_file = "C:\\path\\to\\epa\\api.txt"
    >>> api_key = read_line_from_file(api_file)
    >>> archive_epa_cams(2022, api_key, 'daily', 60)
    """
    # Import here to avoid circular referencing
    from electricitylci.cems_data import CEMS_STATES

    # Check that the user provided a valid API
    cam_api = "https://www.epa.gov/power-sector/cam-api-portal#/api-key-signup"
    api_key = check_api(api_key, "EPA", cam_api)

    # Check that the user selects a valid period
    valid_cams_periods = ['hourly', 'daily', 'annual']
    if period not in valid_cams_periods:
        warn_msg = (
            "Expected, '%s', received '%s'" % (
                ", ".join(valid_cams_periods), period
            )
        )
        raise ValueError(warn_msg)

    # Column naming scheme to be consistent across datasets.
    c_map = {
        'stateCode': 'state',
        'facilityName': 'facility_name',
        'facilityId': 'plant_id_eia',
        'year': 'year',
        'grossLoad': 'gross_load_mwh',
        'steamLoad': 'steam_load_1000_lbs',
        'so2Mass': 'so2_mass_tons',
        'co2Mass': 'co2_mass_tons',
        'noxMass': 'nox_mass_tons',
        'heatInput': 'heat_content_mmbtu'
    }
    # Columns to check for data (row dropped if all entries are NaN)
    data_cols = [
        'gross_load_mwh',
        'steam_load_1000_lbs',
        'so2_mass_tons',
        'co2_mass_tons',
        'nox_mass_tons',
        'heat_content_mmbtu',
    ]

    # Create the new API URL
    cam_url = CAM_API_URL.replace("/annual/", f"/{period}/")

    start_date = datetime.date(year, 1, 1)
    end_date = datetime.date(year, 12, 31)

    for state in CEMS_STATES:
        # Define the state-level daily CEMS data file
        archive_file = "epacems_%s_%d%s.csv" % (period, year, state.lower())

        # Add a check to avoid re-running the API for files already archived
        _found = find_file_in_folder(output_dir, [archive_file,], False)
        if _found is not None:
            logging.info("Found archive, '%s'" % archive_file)
            continue

        # Prepare the empty data frame
        df = pd.DataFrame(columns=list(c_map.values()))

        _success = True
        cur_date = start_date
        while cur_date < end_date and _success:
            # HOTFIX: use monthly periods for hourly and daily queries
            nxt_date = next_month(cur_date) - datetime.timedelta(days=1)
            if period == 'annual':
                # For annual query, set to end date
                nxt_date = end_date

            # Courtesy update to user; these API calls can take hours to run
            logging.info("Querying %s data for %s (%s to %s)" % (
                period, state, cur_date.isoformat(), nxt_date.isoformat()
            ))

            # Initialize variables to start the API query for all records.
            recs_received = 0
            recs_total = 2 # needs to >1 to initiate the loop
            page_no = 1
            while recs_received < (recs_total - 1):
                # Build the params; the page number will increment
                params = {
                    'api_key': api_key,
                    'beginDate': cur_date.isoformat(),
                    'endDate': nxt_date.isoformat(),
                    'stateCode': state,
                    'page': page_no,
                    'perPage': 500,  # max allowable by API is 500
                }
                # Query the API; url_tries will max with no data upon failing
                # HOTFIX: incorporate time out parameter [250825; TWD]
                max_tries = 4

                try:
                    js_list, url_tries, h_dict = read_from_api(
                        cam_url,
                        params=params,
                        max_tries=max_tries,
                        time_out=time_out
                    )
                except Exception as e:
                    # Hitting urllib3 and requests errors; just kill this state
                    logging.warning("API failed with error, '%s'" % str(e))
                    js_list = []  # add zero to recs received
                    h_dict = {}   # set total recs to zero
                    url_tries = max_tries # set success to false

                # EPA's rate limit is 1000 requests per hour.
                # This limits you to 3.6 seconds per request to avoid exceeding.
                # The API may recommend a different wait time.
                # Daily data has roughly 12k records per state; with 49 states,
                # that's ~600k records; that's 1200 requests, which is more than
                # the 1000 per hour rate limit, so let's impose the 3.6s wait
                sleep_time = h_dict.get("Retry-After", 3.6)
                sleep_time = float(sleep_time)
                time.sleep(sleep_time)

                # update the total records and received records
                recs_total = h_dict.get('X-Total-Count', 0)
                recs_total = int(recs_total)
                recs_received += len(js_list)

                tmp_df = pd.DataFrame.from_dict(js_list).rename(columns=c_map)

                # HOTFIX: it may be valid for a month to have no data.
                # only skip if API fails
                # If no data or API failed, stop the query (incomplete data)
                if len(tmp_df) == 0 and url_tries < max_tries:
                    logging.warning("No data for this query!")
                elif len(tmp_df) == 0 and url_tries >= max_tries:
                    _success = False
                    logging.warning(
                        "Failed to retrieve data for %s %s!" % (state, year)
                    )
                elif len(df) == 0 and len(tmp_df) > 0:
                    # First time, set df
                    df = tmp_df.copy()
                else:
                    # We've been here before. We're going in circles, Sam!
                    # NOTE: columns with all NaNs will raise a FutureWarning
                    df = pd.concat([df, tmp_df], ignore_index=True)

                # Increment page to continue
                page_no += 1

            # Increment the current day by one month
            cur_date = next_month(cur_date)

        # NOTE: decision here is to save only the rows that have data.
        # Rows with NaN values in all data columns are dropped.
        # If you favor a more complete time series (with data gaps), then
        # comment this line out.
        df = df.dropna(subset=data_cols, how='all')

        # Only save state's data if successful
        if len(df) > 0 and _success:
            # Writes to electricitylci's output folder.
            write_csv_to_output(archive_file, df)
        else:
            logging.warning("Failed to write, %s" % archive_file)


def check_api(key, owner, r_txt):
    """Helper function to check and request for API key.

    Parameters
    ----------
    key : str, Nonetype
        The key to be checked.
    owner : str
        The API owner (e.g., 'EDX', 'EIA', or 'EPA').
    r_txt : str
        Helper text for acquiring an API key (e.g., registration URL).

    Returns
    -------
    str
        API key as provided by the user.
    """
    if key is None or key == "":
        key = input("Enter %s API key: " % owner)
        key = key.strip()
        if key == "":
            logging.warning(
                "No API key given!"
                f"Sign up here: {r_txt}"
            )
    return key


def check_output_dir(out_dir):
    """Helper method to ensure a directory exists.

    If a given directory does not exist, this method attempts to create it.

    Parameters
    ----------
    out_dir : str
        A path to a directory.

    Returns
    -------
    bool
        Whether the directory exists.
    """
    if not os.path.isdir(out_dir):
        try:
            # Start with super mkdir
            os.makedirs(out_dir)
        except:
            logging.warning("Failed to create folder %s!" % out_dir)
            try:
                # Revert to simple mkdir
                os.mkdir(out_dir)
            except:
                logging.error("Could not create folder, %s" % out_dir)
            else:
                logging.info("Created %s" % out_dir)
        else:
            logging.info("Created %s" % out_dir)

    return os.path.isdir(out_dir)


def clean_data_store():
    """This method is designed to delete data files from the various
    data stores used in ElectricityLCI, skipping certain directories
    (e.g., hidden and archived), skipping certain file types (i.e.,
    not defined in the ``data_file_types`` list), and, optionally,
    filtered by data provider and year.

    Currently set to delete 2022 files/folders from electricitylci data store.

    For developers only.
    """
    ans = input(
        "Did you mean to clean your data store? If not, ctrl+c to escape now!")

    # NOTE
    # Define folders to skip over. For example, if you have EBA.zip files
    # from earlier time periods (e.g., you are trying to run ELCI_1), make
    # sure you keep a backup version of it in an archive or hidden folder to
    # avoid getting caught in this cleaner.
    skip_dirs = [
        'archive',
        'hidden',
        'output'
    ]

    # Target file extensions to clean
    data_file_types = [
        '.csv',
        '.json',
        '.parquet',
        '.pdf',
        '.xls',
        '.xlsx',
        '.zip',
    ]

    # Bools; to be modified by the user (or as method parameters)
    incl_elci = True
    incl_stewi = False
    incl_combo = False
    incl_fm = False
    incl_fedefl = False
    incl_year = True

    # The filter; will only delete files with this year in their filename
    year = 2022

    ds = _build_data_store(data_file_types, skip_dirs)
    for k in ds.keys():
        if k == 'electricitylci' and incl_elci:
            _process_files(ds[k]['files'], incl_year, year)
            _process_folders(ds[k]['path'])
        elif k == 'stewi' and incl_stewi:
            _process_files(ds[k]['files'], incl_year, year)
            _process_folders(ds[k]['path'])
        elif k == 'stewicombo' and incl_combo:
            _process_files(ds[k]['files'], incl_year, year)
            _process_folders(ds[k]['path'])
        elif k == 'facilitymatcher' and incl_fm:
            _process_files(ds[k]['files'], incl_year, year)
            _process_folders(ds[k]['path'])
        elif k == 'fedelemflowlist' and incl_fedefl:
            _process_files(ds[k]['files'], incl_year, year)
            _process_folders(ds[k]['path'])


def convert_factor(from_unit: str, to_unit: str) -> float:
    """Return a cached scalar multiplier from ``from_unit`` to ``to_unit``."""
    key = (from_unit, to_unit)
    if key not in UNIT_FACTORS:
        UNIT_FACTORS[key] = float(pq.convert(1.0, from_unit, to_unit))
    return UNIT_FACTORS[key]


# TODO: Link this to read_ba_codes(); disconnected!
def create_ba_region_map(match_fn="BA code match.csv",
                         region_col="ferc_region"):
    """Generate a pandas series for mapping a region to balancing authority.

    Used in eia860_facilities.py

    Parameters
    ----------
    match_fn : str, optional
        The mapping data file, by default "BA code match.csv"
    region_col : str, optional
        The column name from the mapping file associated with the region to be
        mapped to balancing authority code. For default data file, valid
        options include, 'ferc_region,' 'eia_region,' and 'Balancing Authority
        Code,' the latter is trivial as it maps itself.
        Defaults to "ferc_region."

    Returns
    -------
    pandas.Series
        A series with indices associated with balancing authority codes and
        values from the requested region column (e.g., ferc_region).

    Notes
    -----
    Note that this method is only called by :func:`eia860_balancing_authority`
    found in eia860_facilities.py, which itself is only called when the method
    receives a 'regional_aggregation' parameter. Note that
    :func:`eia860_balancing_authority` is called in combinator.py,
    eia_io_trading.py, generation.py, and hydro_upstream.py; and none of these
    send the regional aggregation parameter; therefore this method is
    likely unused.

    Examples
    --------
    >>> m = create_ba_region_map()
    >>> m.head()
    Balancing Authority Code
    AEC        SE
    AECI     MISO
    AVA        NW
    AZPS       SW
    BANC    CAISO
    Name: ferc_region, dtype: object
    """
    match_path = os.path.join(data_dir, match_fn)
    region_match = pd.read_csv(match_path, index_col=0)
    region_match["Balancing Authority Code"] = region_match.index
    try:
        map_series = region_match[region_col]
    except KeyError:
        if 'ferc' in region_col.lower():
            region_col = 'ferc_region'
        elif 'eia' in region_col.lower():
            region_col = 'eia_region'
        elif 'ba' in region_col.lower():
            region_col = "Balancing Authority Code"
        elif 'us' in region_col.lower():
            region_col = 'ferc_region'
        else:
            logging.warning(
                f"regional_col value is {region_col} - "
                "a mapping for this does not exist, "
                "using ferc_region instead")
            region_col = 'ferc_region'
        map_series = region_match[region_col]

    return map_series


def decode_str(bstring):
    """Return a Python string.

    Decodes a byte string.

    Parameters
    ----------
    bstring : bytes
        An encoded byte string.

    Returns
    -------
    str
        A Python string.
    """
    if isinstance(bstring, bytes):
        try:
            bstring = bstring.decode("utf-8")
        except:
            bstring = ""
    elif isinstance(bstring, str):
        pass
    else:
        bstring = ""
    return bstring


def download(url, file_path):
    """Helper method to download a file from a URL.

    Parameters
    ----------
    url : str
        Universal resource locator
    file_path : str
        A local file path where the URL resource should be saved.

    Returns
    -------
    bool
        Whether the resource file was downloaded successfully.
    """
    is_success = True
    #adding 20s timeout to avoid long delays due to server issues.
    r = requests.get(url, timeout=20)
    if r.ok:
        logging.info("Downloading from %s" % url)
        with open(file_path, 'bw') as f:
            f.write(r.content)
    else:
        logging.warning("Download failed!")
        is_success = False

    return is_success


def download_edx(resource_id, api_key, output_dir):
    """Download a resource from EDX to a given folder.

    Parameters
    ----------
    resource_id : str
        Resource ID (see id field) for a file on EDX.
    api_key : str
        User's API key (found on user's home page on EDX).
    output_dir : str
        A folder path to save the resource (will be created, if it does not
        exist).

    Returns
    -------
    tuple
        A tuple of length two:

        - bool, Whether the download was successful (or file already exists).
        - str, the resource file name (does not include the path).

    Notes
    -----
    Methods based on EDX API documentation
    https://edx.netl.doe.gov/sites/edxapidocs/downloadResourceFiles.html
    """
    # Catch missing API key.
    if api_key is None or api_key ==  '':
        api_key = input("Enter your EDX API key: ")

    # Define API headers and parameters.
    headers = {
        "EDX-API-Key": api_key,
        "User-Agent": 'EDX-USER',
    }
    params = {'resource_id': resource_id}
    url = 'https://edx.netl.doe.gov/api/3/resource_download'

    # Get filename from headers.
    logging.info("Sending request to EDX for resource data...")
    response_head = requests.head(url, headers=headers, params=params)
    if response_head.status_code != 200:
        err_str = (
            f"Failed to get EDX {resource_id} resource data. "
            f"Status code: {response_head.status_code}. "
        )
        logging.error(err_str)
        return (False, None)

    # Set the filename from the Content-Disposition header if available
    filename = None
    content_disposition = response_head.headers.get('Content-Disposition')
    if content_disposition and 'filename=' in content_disposition:
        filename = content_disposition.split('filename=')[-1].strip('"')

    # Get the content length from headers and determine resource size.
    content_length = response_head.headers.get('Content-Length')
    resource_size = int(content_length) if content_length is not None else None

    logging.debug("Resource Name: %s" % filename)
    logging.debug(f"Resource Size: {resource_size} bytes")

    # HOTFIX: assign the output directory
    if filename is not None and check_output_dir(output_dir):
        filename = os.path.join(output_dir, filename)

    # Determine if partial file exists
    existing_size = 0
    if os.path.exists(filename):
        existing_size = os.path.getsize(filename)
        logging.warning(
            "File already exists. "
            f"The current file size is: {existing_size} bytes."
        )

        if resource_size is not None:
            logging.info(f"Resource file size: {resource_size} bytes")
            if existing_size >= resource_size:
                logging.info(
                    f"File already fully downloaded in {output_dir}."
                )
                return (True, os.path.basename(filename))

        headers['Range'] = f'bytes={existing_size}-'
        logging.info(f"Resuming download from byte: {existing_size}")
    else:
        logging.info(f"Starting download for: {filename}")

    # Begin download stream
    logging.debug(" ".join([str(headers), url]))
    response = requests.get(url, headers=headers, params=params, stream=True)

    logging.debug(f"Download response status code: {response.status_code}")
    if response.status_code in (200, 206):
        # If the server returns a 206 (for partial content), use 'ab' mode to
        # append
        mode = 'ab' if response.status_code == 206 else 'wb'
        total_bytes = existing_size

        logging.info(f"Saving to: {os.path.abspath(filename)}")
        with open(filename, mode) as f:
            for chunk in response.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
                    total_bytes += len(chunk)
                    if resource_size:
                        percent = (total_bytes / resource_size) * 100
                        print(
                            f"\rDownloaded: {total_bytes} bytes "
                            f"({percent:.2f}%)",
                            end='',
                            flush=True
                        )
                    else:
                        # If resource size is unknown, just show bytes
                        # downloaded
                        print(
                            f"\rDownloaded: {total_bytes} bytes",
                            end='',
                            flush=True
                        )

        print(f"\nDownload complete.")
        logging.debug(f"Total bytes downloaded: {total_bytes}")
        return (True, os.path.basename(filename))
    else:
        logging.error(f"Download Failed. Status code: {response.status_code}")
        try:
            logging.debug("Response:", response.json())
        except Exception:
            logging.debug("Non-JSON response:", response.text)
        return (False, None)


def download_unzip(url, unzip_path):
    """
    Download and extract contents from a .zip file from a given url to a given
    path.

    The output folder is created if it does not already exist.

    Parameters
    ----------
    url : str
        Valid URL to download the zip file
    unzip_path : str or path object
        Destination to unzip the data
    """
    #adding 20s timeout to avoid long delays due to server issues.
    r = requests.get(url, timeout=20)
    content_type = r.headers["Content-Type"]
    if "zip" not in content_type and "-stream" not in content_type:
        err_msg = (
            "Failed to find ZIP stream in HTTP content, '%s'; "
            "this is not a ZIP file!") % (content_type)
        logging.error(err_msg)
        raise ValueError("URL does not point to valid zip file")

    z = zipfile.ZipFile(io.BytesIO(r.content))
    z.extractall(path=unzip_path)


def fill_default_provider_uuids(dict_to_fill, *args):
    """
    Fill UUIDs for default providers.

    For default providers in the specified dictionary (dict_to_fill) using any
    number of other dictionaries given in args to find the matching process and
    provide the UUID. This is to ensure all the required data for providers is
    available for openLCA.

    Parameters
    ----------
    dict_to_fill : dict
        A dictionary in the openLCA schema with processes that have
        input exchanges with default provider names provided but not
        UUIDs.
    *args: dictionary
        Any number of dictionaries to search for matching processes
        for the UUIDs

    Returns
    -------
    dict
        The dict_to_fill input with UUIDs filled in where matching
        processes were found.
    """
    found = False
    dict_list = list(args)
    list_of_dicts = [isinstance(x,dict) for x in dict_list]
    logging.info("Attempting to find UUIDs for default providers...")
    if all(list_of_dicts):
        for key in dict_to_fill.keys():
            for exch in dict_to_fill[key]['exchanges']:
                # BUG: no key, input; is this "is_input"?
                if exch['input'] is True and isinstance(exch['provider'],dict):
                    found = False
                    for src_dict in args:
                        for src_key in src_dict.keys():
                            if src_dict[src_key]["name"]==exch["provider"]["name"] and isinstance(src_dict[src_key]["uuid"],str):
                                exch["provider"]["@id"]=src_dict[src_key]["uuid"]
                                logging.debug(
                                    f"UUID for {exch['provider']} found")
                                found = True
                                break;
                        if found:
                            break;
                    if not found:
                        logging.info(f"UUID for {exch['provider']} not found")
    else:
        logging.warning(f"All arguments into function must be dictionaries")
    return dict_to_fill


def filter_out_zero(df, col_name):
    """Filter all rows with zero value in a given column from a pandas data
    frame.

    Parameters
    ----------
    df : pandas.DataFrame
        A data frame that must have a column, ``col_name`` that is numeric.
    col_name : str
        A column name in ``df`` that may have zero values that correspond to
        rows that are unwanted.

    Returns
    -------
    pandas.DataFrame
        The same data frame that is sent where rows with a zero value in
        ``col_name`` are dropped.

    Raises
    ------
    IndexError
        If the column name does not exist in the data frame.
    TypeError
        If the column's data type is not numeric (must be able to have a zero
        value).
    """
    if col_name not in df.columns:
        raise IndexError("Column, '%s', not in data frame!" % col_name)
    if not pd.api.types.is_numeric_dtype(df[col_name]):
        raise TypeError("Column, '%s', is not numeric!" % col_name)

    zero_filter = df[col_name] != 0
    logging.debug(
        "Dropping %d rows from column, '%s'" % (zero_filter.sum(), col_name)
    )
    return df.loc[zero_filter, :]


def find_file_in_folder(folder_path, file_pattern_match, return_name=True):
    """Search a folder for files matching a pattern.

    Parameters
    ----------
    folder_path : str
        An existing directory path.
    file_pattern_match : list
        A list of keywords used to match a file name.
    return_name : bool, optional
        Whether to return the filename identified in addition to the full path,
        by default True

    Returns
    -------
    str or tuple
        The file path or, if `return_name` is true, a tuple of the file path
        and its basename.

    Examples
    --------
    >>> import os
    >>> from electricitylci.globals import paths
    >>> my_dir = os.path.join(paths.local_folder, 'f923_2016')
    >>> find_file_in_folder(my_dir, ['2_3_4_5', 'csv'], True)
    (
      '~/electricitylci/f923_2016/                                 \
       EIA923_Schedules_2_3_4_5_M_12_2016_Final_Revision_page_1.csv',
      'EIA923_Schedules_2_3_4_5_M_12_2016_Final_Revision_page_1.csv')
    """
    files = os.listdir(folder_path)

    # Would be more elegant with glob but this works to identify the
    # file in question.
    file_path = None
    file_name = None

    for f in files:
        # modified this so that we can search for multiple strings in the
        # file name - mostly to support different pages of csv files from 923.
        if all(a in f for a in file_pattern_match):
            file_name = f

    if file_name:
        file_path = os.path.join(folder_path, file_name)

    if not return_name:
        return file_path
    else:
        return (file_path, file_name)


def find_upstream_location(process_name, fuel_type):
    """Helper function to extract regional names from upstream processes
    including coal, oil, gas, nuclear, and construction.

    Parameters
    ----------
    process_name : str
        A process name (e.g., 'natural gas extraction, processing, and transport - Northeast')
    fuel_type : str
        A fuel type (e.g., 'GAS')

    Returns
    -------
    str
        Location string (e.g., 'US', 'Northeast', or 'RFO PADD 5').

    Notes
    -----
    This method is specifically designed to work with eLCI process names,
    not ILCD process names. At time of writing, ILCD naming is assumed to
    a post-processing step (configurable in the model specs YAML) that
    changes process names without changing UUIDs that are built on the
    original eLCI process names.

    See reference to method in ``_process_table_creation_gen`` in
    upstream_dict.py.

    Examples
    --------
    >>> find_upstream_location(
    ...     'power plant construction - solar_thermal_const - US Average',
    ...     'SOLARTHERM_CONSTRUCTION')
    'US'
    >>> find_upstream_location(
    ...     'natural gas extraction, processing, and transport - Northeast',
    ...     'GAS')
    'Northeast'
    """
    match fuel_type:
        case 'coal_transport' | 'NUCLEAR' | 'OIL':
            return 'US'
        case 'COAL':
            # Search across basin names
            for basin_name in COAL_BASIN_CODES:
                if basin_name in process_name:
                    return basin_name
        case 'GAS':
            # Take the words after the last hyphen.
            return process_name.rpartition('-')[-1].strip()
        case name if name.endswith('CONSTRUCTION'):
            # Note that some BA names have hyphens, so stop at the first two.
            loc_parts = process_name.split("-", 2)
            # Clean up the location name
            loc_name = loc_parts[2].strip() if len(loc_parts) > 2 else ""
            # Correct for national average construction
            if loc_name == 'US Average':
                loc_name = 'US'
            return loc_name
        case _:
            # All others will be treated thusly.
            return ""


def find_worksheet_header_row(workbook, worksheet, keywords, num_rows_to_scan):
    """Dynamically scans the top rows of an Excel worksheet to find the
    header row based on a list of identifying keywords.

    This function reads a limited number of rows (num_rows_to_scan) without a
    header, iterates through them, and checks if all provided keywords are
    present in any single row's content. It is designed to handle Excel files
    where the header row position changes across different vintages.

    Parameters
    ----------
    workbook : str
        The file path to the Excel workbook (.xlsx, .xls, etc.).
    worksheet : str, int
        The name (str) or index (int) of the worksheet to scan.
    keywords : list
        A list of required column names (or parts of names) that uniquely
        identify the correct header row. Matching is case-insensitive.
    num_rows_to_scan : int
        The maximum number of initial rows to read from the worksheet to
        search for the header.

    Returns
    -------
    int
        The 0-based row index of the detected header, or -1 if the header
        was not found within the scanned range or if an error occurred.

    Examples
    --------
    >>> wb = 'data.xlsx'
    >>> ws = 'Sheet1'
    >>> required_cols = ['Year', 'Emissions', 'Region']
    >>> idx = find_worksheet_header_row(wb, ws, required_cols, 20)

    Notes
    -----
    This method was built using Gemini AI.
    """
    header_row_index = -1

    try:
        # A temporary slice of the worksheet.
        df_temp = pd.read_excel(
            workbook,
            header=None,
            sheet_name=worksheet,
            nrows=num_rows_to_scan
        )
        for idx, row in df_temp.iterrows():
            # Convert to single, lowercase string for keyword checking
            row_content = ' '.join(
                row.dropna().astype(str).str.lower().tolist()
            )
            if all(keyword.lower() in row_content for keyword in keywords):
                header_row_index = idx
                break

        if header_row_index == -1:
            logging.error(
                "Header row not found in the first %d rows!" % (
                    num_rows_to_scan
                )
            )
    except FileNotFoundError:
        logging.error("Failed to find Excel workbook!")
    except Exception as e:
        logging.error("Unexpected error, %s" % str(e))

    return  header_row_index


def get_ba_abbr_list(keep_hawaii=False):
    """Helper method to return list of balancing authority short codes with or without HECO."""
    ba_map = get_ba_map()
    ba_list = sorted(list(ba_map.values()))
    if not keep_hawaii:
        ba_list = [x for x in ba_list if x != 'HECO']
    return ba_list


def get_ba_map():
    """Return a dictionary of balancing authority names and their abbreviations.

    Parameters
    ----------
    year : int
        The year for eLCI generation data.

    Returns
    -------
    dict
        A dictionary with keys of balancing authority names (as per EIA 923)
        and values of abbreviations.
    """
    ba_codes = read_ba_codes()
    ba_map = {}
    for idx, row in ba_codes.iterrows():
        ba_map[row['BA_Name']] = idx

    return ba_map


def get_logger(stream=True, rfh=True, str_lv='INFO', rfh_lv='DEBUG'):
    """A helper function for creating or retrieving a root logger with
    only one instance of stream and/or rotating file handler.

    Parameters
    ----------
    stream : bool, optional
        Whether to create a stream handler, by default True
    rfh : bool, optional
        Whether to create a rotating file handler, by default True
    str_lv : str, optional
        Stream handler logging level, by default 'INFO'
    rfh_lv : str, optional
        Rotating file handler logging level, by default 'DEBUG'

    Returns
    -------
    logging.Logger
        The root logger.

    Notes
    -----
    This could be expanded to allow the user to set the logging
    level of a specific handler (or just overwrite all levels).
    """
    # Create/retrieve the root logger
    log = logging.getLogger()
    log.setLevel("DEBUG")

    # Define log format
    rec_format = (
        "%(asctime)s.%(msecs)03d:%(levelname)s:%(module)s:%(funcName)s:"
        "%(message)s")
    formatter = logging.Formatter(rec_format, datefmt='%Y-%m-%d %H:%M:%S')

    # Check what handlers the root logger already has
    has_stream = False
    has_rfh = False
    for h in log.handlers:
        if h.name == 'elci_stream':
            has_stream = True
            h.setLevel(str_lv)      # handle level change requests
        elif h.name == 'elci_rfh':
            has_rfh = True
            h.setLevel(rfh_lv)

    # Create stream handler for info messages
    if stream and not has_stream:
        s_handler = logging.StreamHandler()
        s_handler.setLevel(str_lv)
        s_handler.setFormatter(formatter)
        s_handler.set_name('elci_stream')
        s_handler.stream = sys.stdout   # won't show pink in Jupyter notebook
        log.addHandler(s_handler)

    # Create file handler for debug messages
    if rfh and not has_rfh:
        log_filename = "elci.log"
        check_output_dir(output_dir)
        log_path = os.path.join(output_dir, log_filename)
        f_handler = RotatingFileHandler(
            log_path, backupCount=9, encoding='utf-8')
        f_handler.setLevel(rfh_lv)
        f_handler.setFormatter(formatter)
        f_handler.set_name('elci_rfh')
        log.addHandler(f_handler)

    # Clean-up step; all unnamed log handlers get elevated to critical.
    #  NOTE: alternatively, we could drop all unnamed loggers.
    num_handlers = len(log.handlers)
    for i in range(num_handlers):
        if not log.handlers[i].name:
            log.handlers[i].setLevel("CRITICAL")

    return log


def get_nrel_rec(year):
    """Create state-level voluntary green power generation (MWh) data frame.

    Notes
    -----
    Data are based on the NLR Green Power Data by State (2013-2023)[1]_.
    Estimates are based on green power generated in each state, regardless of
    where the renewable energy certificate (REC) is retired.
    Some state-level totals do not add up to market-wide totals because some
    green power is purchased from Canada.

    There is an estimated 192.1 million MWh sold in 2020.

    [1] E. O'Shaughnessy, S. Jena, and D. Salyer. 2024. Status and Trends in
    the Voluntary Market (2023 Data). Golden, CO: NLR.

    See also
    --------
    1.  https://www.nlr.gov/analysis/renewable-power
    2.  https://data.nlr.gov/submissions/174

    Parameters
    ----------
    year : int
        The year for REC sales data.

    Returns
    -------
    pandas.DataFrame
        A data frame with state-based green electricity generated (MWh).
        The "State" column provides the two-letter U.S. state name
        abbreviations and the "Total" column provides the total green
        electricity generated and sold as a REC in MWh.

        Other columns include:
        - "Year" (matches the year provided)
        - "Utility Green Pricing"
        - "Utility Renewable Contracts"
        - "Competitive Suppliers"
        - "Unbundled RECs"
        - "CCAs" (community choice aggregations)
        - "PPAs" (power purchase agreements)

    Examples
    --------
    >>> my_df = get_rec(2023)
    """
    # Make sure year is an integer and in the valid range
    if not isinstance(year, int):
        raise TypeError("Year should be an integer not, %s" % type(year))
    if year not in range(2016, 2025, 1):
        raise ValueError("Year should be between 2016-2024, not %d" % year)

    # Define the NLR data store
    nrel_dir = os.path.join(paths.local_path, "nlr")
    if check_output_dir(nrel_dir):
        logging.debug("NLR data store exists")

    # Define the NLR REC Excel workbook file path
    rec_name = os.path.basename(NREL_REC_URL)
    rec_path = os.path.join(nrel_dir, rec_name)

    # If file does not exist, download Excel workbook
    if not os.path.exists(rec_path):
        download(NREL_REC_URL, rec_path)

    if not os.path.exists(rec_path):
        raise OSError(
            "Failed to download NLR Voluntary Renewable Procurement workbook!"
        )

    # Dynamically find header row (it may change depending on the workbook year)
    header_row = find_worksheet_header_row(
        rec_path,
        "State-Level Generation",
        ["state", "year", "PPAs", "total"],
        20
    )

    # Sheet name, header, and index are based on examining the file.
    df = pd.read_excel(
        rec_path,
        sheet_name="State-Level Generation",
        header=header_row,
        index_col=None
    )
    # Ensure year is integer for comparison purposes
    df["Year"] = df["Year"].astype(int)
    df = df.loc[df["Year"]==year]
    return df


def get_stewi_invent_years(year):
    """Helper function to return inventory years of interest from StEWI.
    See https://github.com/USEPA/standardizedinventories for inventory names
    and years, which are hard-coded here.

    Parameters
    ----------
    year : int
        An inventory vintage (e.g., 2020).

    Returns
    -------
        dict
            A dictionary of inventory codes and their most recent year of
            data available (less than or equal to the year provided).

    Notes
    -----
    This method answers the question, which inventories of interest should
    go into the modelconfig files (``inventories_of_interest`` attribute) for
    a given year.

    Depends on :func:`linear_search`.

    In eLCI, the inventories of interest configuration parameter cares about
    the following data providers,

    - eGRID
    - TRI
    - NEI
    - RCRAInfo

    Examples
    --------
    >>> get_stewi_invent_years(2019)
    """
    # A dictionary of StEWI inventories and their available vintages
    # NOTE: inventories not considered in eLCI are commented out.
    STEWI_DATA_VINTAGES = {
        # 'DMR': [x for x in range(2011, 2023, 1)],
        # 'GHGRP': [x for x in range(2011, 2023, 1)],
        'eGRID': [2014, 2016, 2018, 2019, 2020, 2021, 2022, 2023],
        'NEI': [2011, 2014, 2017, 2020],
        'RCRAInfo': [x for x in range(2011, 2024, 2)],
        'TRI': [x for x in range(2011, 2024, 1)],
    }

    r_dict = {}
    for key in STEWI_DATA_VINTAGES.keys():
        avail_years = STEWI_DATA_VINTAGES[key]
        y_idx = linear_search(avail_years, year)
        if y_idx != -1:
            r_dict[key] = STEWI_DATA_VINTAGES[key][y_idx]
    return r_dict


def join_with_underscore(items):
    """A helper method to concatenate items together using an underscore.

    If the items are not strings, they are cast to strings.
    If the items are a dictionary, only the keys are concatenated.

    Parameters
    ----------
    items : list, tuple
        An iterable object with values to be concatenated.

    Returns
    -------
    str
        An underscore joined string of values.

    Examples
    --------
    >>> join_with_underscore(['a', 'b', 'c'])
    'a_b_c'
    >>> join_with_underscore({'a': 1, 'b': 2, 'c': 3})
    'a_b_c'
    >>> join_with_underscore([i for i in range(10)])
    '0_1_2_3_4_5_6_7_8_9'
    """
    type_cast_to_str = False
    for x in items:
        if not isinstance(x, str):
            type_cast_to_str = True
    if type_cast_to_str:
        items = [str(x) for x in items]
    return "_".join(items)


def linear_search(lst, target):
    """Backwards search for the value less than or equal to a given value.

    Parameters
    ----------
    lst : list
        A list of numerically sorted data (lowest to highest).
    target : int, float
        A target value (e.g., year).

    Returns
    -------
    int
        The index of the search list associated with the value equal to or
        less than the target, else -1 for a target out-of-range (i.e., smaller than the smallest entry in the list).

    Examples
    --------
    >>> NEI_YEARS = [2011, 2014, 2017, 2020]
    >>> linear_search(NEI_YEARS, 2020)
    3
    >>> linear_search(NEI_YEARS, 2019)
    2
    >>> linear_search(NEI_YEARS, 2018)
    2
    >>> linear_search(NEI_YEARS, 2010)
    -1
    """
    for i in range(len(lst) - 1, -1, -1):
        if lst[i] <= target:
            return i
    return -1


def make_valid_version_num(foo):
    """
    Strip letters from a string to keep only digits and dots in order to make
    the version number valid in olca-schema processes.

    Notes
    -----
    See also: http://greendelta.github.io/olca-schema/html/Process.html

    Parameters
    ----------
    foo : str
        A string of the software version.

    Returns
    -------
    str
        Same string with only numbers and periods.
    """
    result = re.sub('[^0-9,.]', '', foo)
    return result


def map_ba_codes(df):
    """Map balancing authority abbreviation codes based on EIA Form 930 naming.

    Parameters
    ----------
    df : pandas.DataFrame
        A data frame with column, 'Subregion' or 'BA_NAME' used to match
        against balancing authority abbreviation map.

    Returns
    -------
    pandas.DataFrame
        The same as the sent data frame with a new column, "BA_CODE".
    """
    m_col = 'Subregion'
    if 'Subregion' not in df.columns and 'BA_NAME' in df.columns:
        m_col = 'BA_NAME'
    elif 'Subregion' not in df.columns and 'BA_NAME' not in df.columns:
        logging.warning("No matching column for BA codes!")

    ba_map = get_ba_map()
    df['BA_CODE'] = df[m_col].map(ba_map)
    logging.info("%d mis-matched BA codes" % df['BA_CODE'].isna().sum())
    return df


def next_month(dt0):
    """Move a datetime object to the first day of the next month.

    Parameters
    ----------
    dt0 : datetime.date

    Returns
    -------
    datetime.date

    Notes
    -----
    A. Balogh (2010), ActiveState Code
    http://code.activestate.com/recipes/577274-subtract-or-add-a-month-to-a-datetimedate-or-datet/
    """
    dt1 = dt0.replace(day=1)
    dt2 = dt1 + datetime.timedelta(days=32)
    dt3 = dt2.replace(day=1)
    return dt3


def read_line_from_file(filename):
    """Helper function to read a single-line from a text file.

    Parameters
    ----------
    filename : str
        A text file storing a single line of text (i.e., API key).

    Returns
    -------
    str
        The string read from a text file.

    Examples
    --------
    >>> my_file = "eia_api.txt"
    >>> my_api_key = read_line_from_file(my_file)
    """
    try:
        with open(filename, 'r') as f:
            my_line = f.readline().strip()
            return my_line
    except FileNotFoundError:
        logging.error("Failed to file file, '%s'!" % filename)
        return None
    except Exception as e:
        logging.error("Unexpected error when reading file, '%s'!" % filename)
        logging.error(f"{e}")
        return None


def read_ba_codes_old():
    """Create a data frame of balancing authority names and codes.

    Provides a common source for balancing authority names, as well as
    FERC an EIA region names.

    Returns
    -------
    pandas.DataFrame
        Index is set to 'BA_Acronym'. Columns include:

        - 'BA_Name' (str)
        - 'NCR ID#' (str)
        - 'EIA_Region' (str)
        - 'FERC_Region' (str)
        - 'EIA_Region_Abbr' (str)
        - 'FERC_Region_Abbr' (str)
    """
    #
    # See EIA 930 Reference Tables for updated list of BA codes
    # https://www.eia.gov/electricity/gridmonitor/about
    ba_codes = pd.concat([
        pd.read_excel(
            os.path.join(data_dir, "BA_Codes_930.xlsx"),
            header=4,
            sheet_name="US"
        ),
        pd.read_excel(
            os.path.join(data_dir, "BA_Codes_930.xlsx"),
            header=4,
            sheet_name="Canada"
        ),
    ])
    ba_codes.rename(
        columns={
            "etag ID": "BA_Acronym",
            "Entity Name": "BA_Name",
            "NCR_ID#": "NRC_ID",
            "Region": "Region",
        },
        inplace=True,
    )
    ba_codes.set_index("BA_Acronym", inplace=True)

    return ba_codes


def read_ba_codes():
    """Create a balancing authority reference table based on EIA 930.

    The new BA codes utility function reads the EIA 930 reference
    table, which includes a comprehensive list of balancing authorities, see
    https://www.eia.gov/electricity/930-content/EIA930_Reference_Tables.xlsx

    Referenced in combinator.py, eia_io_trading.py, and import_impacts.py
    and is utilized elsewhere (e.g., via importing `BA_CODES` from combinator).

    Returns
    -------
    pandas.DataFrame
        A data frame with index BA_CODES and columns:

        - 'BA_Name'
        - 'Time Zone', for example "Eastern," "Central" or "Pacific"
        - 'EIA_Region_Abbr', EIA region code
        - 'EIA_Region', EIA region name
        - 'Generation Only BA', "Yes", "No", or "Unknown"
        - 'Demand by BA Subregion', "Yes", "No", or "Unknown"
        - 'U.S. BA', "Yes" or "No"
        - 'Active BA', "Yes", "No", or "Unknown"
        - 'Activation Date' (str)
        - 'Retirement Date' (str)
        - 'FERC_Region'
        - 'FERC_Region_Abbr'
    """
    # Work with offline file, if possible.
    data_store = os.path.join(paths.local_path, 'eia930')
    data_url = "https://www.eia.gov/electricity/930-content/EIA930_Reference_Tables.xlsx"
    data_file = os.path.basename(data_url)
    data_path_local = os.path.join(data_store, data_file)

    # Download if not available.
    if not os.path.isfile(data_path_local) and check_output_dir(data_store):
        download(data_url, data_path_local)

    # BA-to-FERC mapping is based on an intermediate EIA-to-FERC map,
    # which was completed as a part of Electricity Grid Mix Explorer v4.2.
    # HOTFIX: use region abbreviation to avoid naming conflicts [250508; TWD]
    # See also Issue 291.
    EIA_to_FERC = {
        "CAL": "CAISO",
        "CAR": "Southeast",
        "CENT": "SPP",
        "SPSO": "SPP",  # new; double-check [250508; TWD]
        "TEX": "ERCOT",
        "FLA": "Southeast",
        "MIDA": "PJM",
        "MIDW": "MISO",
        "NE": "ISO-NE",
        "NY": "NYISO",
        "NW": "Northwest",
        "SE": "Southeast",
        "SW": "Southwest",
        "TEN": "Southeast",
        # Add Canada and Mexico
        "CAN": "Canada",
        "MEX": "Mexico",
        # Add Alaska and Hawaii [25.05.08; TWD]
        "AKGD": "Alaska",
        "HIOA": "Hawaii",
    }
    FERC_ABBR = {
        "CAISO": "CAISO",
        "ERCOT": "ERCOT",
        "ISO-NE": "ISO-NE",
        "MISO": "MISO",
        "Northwest": "NW",
        "NYISO": "NYISO",
        "PJM": "PJM",
        "Southeast": "SE",
        "Southwest": "SW",
        "SPP": "SPP",
        # Add Canada and Mexico
        "Canada": "CAN",
        "Mexico": "MEX",
        # Add Alaska and Hawaii
        "Alaska": "AK",
        "Hawaii": "HI",
    }
    logging.debug("Reading EIA930 reference table")
    df = pd.read_excel(data_path_local)
    df = df.rename(columns={
        'BA Code': 'BA_Acronym',
        'BA Name': 'BA_Name',
        'Region/Country Code': 'EIA_Region_Abbr',
        'Region/Country Name': 'EIA_Region',
    })

    # HOTFIX: missing BAs [25.05.08; TWD]
    # Sources:
    #   https://www.energy.gov/femp/balancing-authority-lookup-tool
    #   https://bedes.lbl.gov/bedes-online/egrid-subregion-code
    #   https://www.epa.gov/egrid/detailed-data
    #   https://www.timeanddate.com/time/zone/usa/alaska
    tmp_dict = {
        'BA_Acronym': [
            'GRIS', 'AMPL', 'CEA', 'HECO'],
        'BA_Name': [
            'Gridforce South',
            'Anchorage Municipal Light & Power',
            'Chugach Electric Assn Inc',
            'Hawaiian Electric Co Inc'],
        'EIA_Region_Abbr': [
            'SPSO', 'AKGD', 'AKGD', 'HIOA'],
        'EIA_Region': [
            'SPP South',
            'Alaska Grid',
            'Alaska Grid',
            'Oahu Hawaii Power Grid'],
        'U.S. BA': [
            'Yes', 'Yes', 'Yes', 'Yes'],
        'Time Zone': [
            'Central', 'Alaska', 'Alaska', 'Hawaii'],
        'Active BA': [
            'Unknown', 'Unknown', 'Unknown', 'Unknown'],
        'Generation Only BA': [
            'Unknown', 'Unknown', 'Unknown', 'Unknown'],
        'Demand by BA Subregion': [
            'Unknown', 'Unknown', 'Unknown', 'Unknown'],
    }
    # Remove any new codes already represented in the reference table.
    for _code in tmp_dict['BA_Acronym']:
        if _code in df['BA_Acronym'].values:
            _idx = tmp_dict["BA_Acronym"].index(_code)
            for k in tmp_dict.keys():
                tmp_dict[k].pop(_idx)
    # Append new codes
    df = pd.concat([df, pd.DataFrame(tmp_dict)])

    df['FERC_Region'] = df['EIA_Region_Abbr'].map(EIA_to_FERC)
    df['FERC_Region_Abbr'] = df['FERC_Region'].map(FERC_ABBR)
    df = df.set_index("BA_Acronym")

    return df


def read_from_api(url, params=None, url_try=0, max_tries=5, time_out=20):
    """Return a JSON data response from EIA's API.

    Parameters
    ----------
    url : str
        The URL in proper syntax.
    url_try : int
        Internal counter for URL retries; default is 0
    max_tries : int
        When to stop retrying; default is 5
    time_out : int
        The timeout (in seconds) to wait for an API request return

    Returns
    -------
    tuple
        A tuple of length two.

        - a dict of the JSON response (EIA) or a list of JSON data (EPA)
        - int, the URL try count
        - dict, the response headers (includes the X-total-count for EPA)

    Notes
    ----
    The EPA CAMPD API has a rate limit of 1000 requests per hour:
    https://www.epa.gov/power-sector/cam-api-portal#/frequent-questions.
    (3.6 s per request)

    EIA does not impose throttling, but recommend that you stay under
    9000 requests per hour with no more than 5 requests per second (see FAQ):
    https://www.eia.gov/opendata/documentation.php.
    (0.4 s per request)

    """
    r_dict = {}
    h_dict = {}
    url_try += 1
    # Add 20s timeout to avoid long delays due to server issues.
    if params is not None:
        r = requests.get(url, params=params, timeout=time_out)
    else:
        r = requests.get(url, timeout=time_out)

    r_status = r.status_code
    h_dict = dict(r.headers)
    if r_status == 200:
        # Cast the case-insensitive dictionary to regular Python dict
        try:
            r_dict = r.json()
        except:
            # If at first you fail, try again!
            r_content = decode_str(r.content)
            r_dict = json.loads(r_content)
    else:
        if url_try < max_tries:
            time.sleep(API_SLEEP)
            r_dict, url_try, h_dict = read_from_api(
                url, params, url_try, max_tries, time_out
            )
        else:
            logging.error(
                "Requests failed! Status code '%s'." % r_status
            )

    return (r_dict, url_try, h_dict)


def read_json(json_path):
    """Read a JSON-formatted file into a Python dictionary.

    Parameters
    ----------
    json_path : str
        A file path to a JSON-formatted file.

    Returns
    -------
    dict
        A dictionary-formatted version of the file.
        If any errors are encountered, or if the file does not exist,
        then an empty dictionary is returned.
    """
    r_dict = {}
    if isinstance(json_path, str) and os.path.isfile(json_path):
        try:
            with open(json_path, 'r') as f:
                r_dict = json.load(f)
        except:
            logging.error("Failed to read dictionary from %s" % json_path)
        else:
            logging.info("Read file to JSON")
    elif not os.path.isfile(json_path):
        logging.warning("Failed to find file, %s" % json_path)
    else:
        logging.warning(
            "Expected string file name, received %s" % type(json_path))

    return r_dict


def read_log_file(idx=1):
    """A helper function for analyzing ElectricityLCI's log files.

    Parameters
    ----------
    idx : int, optional
        The log file index (0--9), by default 1

    Returns
    -------
    pandas.DataFrame
        A data frame with rows equal to number of logging statements.
        If the log file is not found, an empty data frame is returned.
        Columns include the following:

        - 'date', timestamp
        - 'level', str, logging level (e.g., 'DEBUG')
        - 'module', str, module name (e.g., 'utils')
        - 'method', str, function name (e.g., 'download_unzip')
        - 'message', str, logging message
    """
    # The standard log file naming scheme
    search_file = "elci.log.%s" % idx
    search_path = os.path.join(output_dir, search_file)

    # See :func:`get_logger` for log file format
    #   (1)date:(2)log lv:(3)log name:(4)function:(5)message
    p = re.compile(
        "^(\\d{4}-\\d{2}-\\d{2}\\s{1}\\d{2}:\\d{2}:\\d{2}\\.+\\d{0,3}):"
        "([A-Z]+):(\\w+):(\\w+):(.*)$"
    )

    # Initialize lists for storing data
    date_lst = []
    level_lst = []
    name_lst = []
    func_lst = []
    msg_lst = []

    # Open the file, parse its contents
    if os.path.isfile(search_path):
        logging.info("Found log file, '%s'!" % search_file)

        with open(search_path, 'r') as f:
            for line in f:
                r = p.match(line)
                if r:
                    date_lst.append(r.group(1))
                    level_lst.append(r.group(2))
                    name_lst.append(r.group(3))
                    func_lst.append(r.group(4))
                    msg_lst.append(r.group(5))

    # Put data (or empty lists) in a data frame.
    df = pd.DataFrame({
        'date': date_lst,
        'level': level_lst,
        'module': name_lst,
        'method': func_lst,
        'message': msg_lst,
    })

    # Convert date strings to datetime objects
    try:
        # NOTE: The decimal seconds show up in my log files [250211;TWD]
        df['date'] = pd.to_datetime(df['date'], format="%Y-%m-%d %H:%M:%S.%f")
    except:
        logging.error(
            "Failed to parse datetime string format (e.g., '%s')" % (
                df.loc[0, 'date'])
        )
        pass

    return df


def read_spreadsheet_ml(path, sheet_name, skiprows=0):
    """Parse Excel 2003 XML Spreadsheet (SpreadsheetML) format.

    EIA distributes some workbooks with a .xls extension that are actually
    SpreadsheetML (XML), which xlrd >= 2.0 and openpyxl both reject.

    Parameters
    ----------
    path : str, Path
        The file path to the XML spreadsheet file (e.g., coalpublic2021.xls)
    sheet_name : str
        The workbook's sheet name (e.g., 'Hist_Coal_Prod')
    skip_rows : int, optional
        The number of rows to skip in the worksheet before reading data.
        Defaults to 0.

    Returns
    -------
    pandas.DataFrame

    Notes
    -----
    The [Iss230](https://github.com/NETL-RIC/ElectricityLCI/issues/230)
    solution contributed by [Artur Donaldson](https://github.com/artur-donaldson-ocl).
    """
    SS = 'urn:schemas-microsoft-com:office:spreadsheet'
    tree = ET.parse(path)
    root = tree.getroot()
    target_ws = None
    for ws in root.iter(f'{{{SS}}}Worksheet'):
        if ws.get(f'{{{SS}}}Name') == sheet_name:
            target_ws = ws
            break
    if target_ws is None:
        raise ValueError(f"Sheet '{sheet_name}' not found in {path}")
    table = target_ws.find(f'{{{SS}}}Table')
    if table is None:
        return pd.DataFrame()
    raw_rows = []
    for row_el in table.findall(f'{{{SS}}}Row'):
        cells = []
        col_pos = 0
        for cell_el in row_el.findall(f'{{{SS}}}Cell'):
            idx = cell_el.get(f'{{{SS}}}Index')
            if idx is not None:
                while len(cells) < int(idx) - 1:
                    cells.append(None)
                col_pos = int(idx) - 1
            data_el = cell_el.find(f'{{{SS}}}Data')
            if data_el is not None:
                dtype = data_el.get(f'{{{SS}}}Type', 'String')
                text = data_el.text
                if dtype == 'Number' and text is not None:
                    try:
                        val = int(text) if '.' not in text else float(text)
                    except ValueError:
                        val = text
                else:
                    val = text
                cells.append(val)
            else:
                cells.append(None)
            col_pos += 1
        raw_rows.append(cells)
    raw_rows = raw_rows[skiprows:]
    if not raw_rows:
        return pd.DataFrame()
    max_cols = max(len(r) for r in raw_rows)
    raw_rows = [r + [None] * (max_cols - len(r)) for r in raw_rows]
    return pd.DataFrame(raw_rows[1:], columns=raw_rows[0])


def rollover_logger(logger):
    """Helper method to rollover a named Rotating File Handler.

    Parameters
    ----------
    logger : logging.Logger
        A logger (e.g., root logger)
    """
    try:
        idx = [x.name for x in logger.handlers].index("elci_rfh")
    except ValueError:
        idx = -1

    # Rollover the rotating file handler (if found)
    if idx != -1:
        logger.handlers[idx].doRollover()


def set_dir(directory):
    """Ensure an output directory exists.

    Notes
    -----
    Generates a directory path, if it does not exist.

    Parameters
    ----------
    directory : str
        A path to a directory.

    Returns
    -------
    str
        The path to an existing directory.
    """
    if not os.path.exists(directory):
        os.makedirs(directory)
    return directory


def write_csv_to_output(f_name, data, to_zip=False, add_index=False):
    """Write data to CSV file in the outputs directory.

    Parameters
    ----------
    f_name : str
        A file name with '.csv' file extension.
    data : str, pandas.DataFrame
        A data object to be written to file.
        A data frame is written using `to_csv` without index.
        A string is written to a plain text file.
    to_zip : bool, optional
        Whether to compress the output data using ZIP format.
        Defaults to false.
    add_index : bool, optional
        Whether to include a data frame's index in the output CSV.
        Defaults to false.

    Raises
    ------
    TypeError : If the data type is not recognized.
    """
    fpath = os.path.join(output_dir, f_name)

    if os.path.isfile(fpath):
        logging.warning("File exists! Overwriting %s" % fpath)

    if isinstance(data, pd.DataFrame):
        if to_zip:
            if not fpath.endswith('.zip'):
                fpath += ".zip"
            try:
                data.to_csv(
                    fpath, encoding="utf-8", compression="zip", index=add_index)
            except:
                raise
            else:
                logging.debug("Saved dataframe to zip.")
        else:
            try:
                data.to_csv(fpath, index=add_index, encoding="utf-8")
            except:
                raise
            else:
                logging.debug("Saved dataframe to CSV.")
    elif isinstance(data, str):
        if to_zip:
            if not fpath.endswith(".zip"):
                fpath += ".zip"
            try:
                with zipfile.ZipFile(fpath,
                             'w',
                             compression=zipfile.ZIP_DEFLATED,
                             compresslevel=3) as z:
                    z.write(data, arcname=os.path.basename(fpath))
            except:
                raise
            else:
                logging.debug("Saved data to zip.")
        else:
            try:
                with open(fpath, 'w') as f:
                    f.write(data)
            except:
                raise
            else:
                logging.debug("Saved data to CSV.")
    else:
        logging.error("Data type, %s, not recognized!" % type(data))
        raise TypeError("Data type, %s, not recognized!" % type(data))
