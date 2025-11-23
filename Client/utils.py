# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #
#                                                                           #
#   OpenBench is a chess engine testing framework by Andrew Grant.          #
#   <https://github.com/AndyGrant/OpenBench>  <andrew@grantnet.us>          #
#                                                                           #
#   OpenBench is free software: you can redistribute it and/or modify       #
#   it under the terms of the GNU General Public License as published by    #
#   the Free Software Foundation, either version 3 of the License, or       #
#   (at your option) any later version.                                     #
#                                                                           #
#   OpenBench is distributed in the hope that it will be useful,            #
#   but WITHOUT ANY WARRANTY; without even the implied warranty of          #
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the           #
#   GNU General Public License for more details.                            #
#                                                                           #
#   You should have received a copy of the GNU General Public License       #
#   along with this program.  If not, see <http://www.gnu.org/licenses/>.   #
#                                                                           #
# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #

import argparse
import hashlib
import os
import platform
import requests
import shutil
import subprocess
import tempfile
import zipfile

## Local imports must only use "import x", never "from x import ..."

IS_WINDOWS = platform.system() == 'Windows' # Don't touch this
IS_LINUX   = platform.system() != 'Windows' # Don't touch this


class OpenBenchFatalWorkerException(Exception):
    def __init__(self, message):
        self.message = 'Restarting Worker: ' + message
        super().__init__(self.message)

class OpenBenchBuildFailedException(Exception):
    def __init__(self, message, logs):
        self.message = message
        self.logs    = logs
        super().__init__(self.message)

class OpenBenchBadBenchException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)

class OpenBenchCorruptedNetworkException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)

class OpenBenchCorruptedBookException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)

class OpenBenchMissingAPICredentialsException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)

class OpenBenchMissingArtifactException(Exception):
    def __init__(self, name, logs):
        self.name = name
        self.logs = logs
        super().__init__(self.name, self.logs)

class OpenBenchBadServerResponseException(Exception):
    def __init__(self):
        self.message = ''
        super().__init__(self.message)

class OpenBenchFailedGenfensException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)

class OpenBenchMisssingPGNException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)


def kill_process_by_name(process_name):

    process_name = os.path.basename(process_name)

    if IS_LINUX:
        subprocess.run(['pkill', '-f', process_name])

    if IS_WINDOWS:
        subprocess.run(['taskkill', '/f', '/im', process_name])


def url_join(*args, trailing_slash=True):

    # Join a set of URL paths while maintaining the correct format
    return '/'.join([f.lstrip('/').rstrip('/') for f in args]) + ['', '/'][trailing_slash]

def credentialed_cmdline_args(parser=None):

    # Adds username, password, and server to the ArgumentParser
    # Defers to the env variables for them, if not provided explicitly

    # Don't require inheritence from an existing ArgumentParser
    if not parser:
        parser = argparse.ArgumentParser()

    # We can use ENV variables for Username, Password, and Server
    req_user   = 'OPENBENCH_USERNAME' not in os.environ
    req_pass   = 'OPENBENCH_PASSWORD' not in os.environ
    req_server = 'OPENBENCH_SERVER'   not in os.environ

    # For clarity, seperate out this help text
    help_user   = 'Username. May also be passed as OPENBENCH_USERNAME environment variable'
    help_pass   = 'Password. May also be passed as OPENBENCH_PASSWORD environment variable'
    help_server = '  Server. May also be passed as OPENBENCH_SERVER   environment variable'

    # Parse all arguments, all of which must exist in some form
    parser.add_argument('-U', '--username', help=help_user    , required=req_user  )
    parser.add_argument('-P', '--password', help=help_pass    , required=req_pass  )
    parser.add_argument('-S', '--server'  , help=help_server  , required=req_server)
    args = parser.parse_args()

    # Fallback on ENV variables for Username, Password, and Server
    args.username = args.username if args.username else os.environ['OPENBENCH_USERNAME']
    args.password = args.password if args.password else os.environ['OPENBENCH_PASSWORD']
    args.server   = args.server   if args.server   else os.environ['OPENBENCH_SERVER'  ]

    return args

def credentialed_request(server, username, password, endpoint):

    target  = url_join(server, *endpoint.split('/'))
    payload = { 'username' : username, 'password' : password }

    return requests.post(data=payload, url=target)

def read_git_credentials(engine):
    fname = 'credentials.%s' % (engine.replace(' ', '').lower())
    # Look in common locations: current dir (Client), alongside this file, then server Config/.
    candidate_dirs = [
        os.getcwd(),
        os.path.dirname(os.path.abspath(__file__)),
        os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, 'Config')),
    ]
    for directory in candidate_dirs:
        fpath = os.path.join(directory, fname)
        if os.path.exists(fpath):
            with open(fpath) as fin:
                return { 'Authorization' : 'token %s' % fin.readlines()[0].rstrip() }
    # Allow overriding via env for quick tests.
    token = os.environ.get('GITHUB_TOKEN') or os.environ.get('GITHUB_PAT')
    if token:
        return { 'Authorization' : 'token %s' % token }
    raise OpenBenchMissingAPICredentialsException('%s not found in %s' % (fname, candidate_dirs))


def engine_binary_name(engine, commit_sha, net_path, private):
    name = '%s-%s' % (engine, commit_sha.upper()[:8])
    if net_path and not private:
        name += '-%s' % (net_path[-8:])
    return name

def check_for_engine_binary(out_path):

    # The point of this is to deal with a lacking .exe
    assert not out_path.endswith('.exe')

    # Check for already having the binary ( Linux )
    if IS_LINUX and os.path.isfile(out_path):
        return out_path

    # Check for already having the binary ( Windows )
    if IS_WINDOWS and os.path.isfile('%s.exe' % (out_path)):
        return '%s.exe' % (out_path)

    # Sanity check to force Windows to have .exe extensions
    if IS_WINDOWS and os.path.isfile(out_path):
        os.rename(out_path, '%s.exe' % (out_path))
        return '%s.exe' % (out_path)

def makefile_command(net_path, make_path, out_path, compiler):

    # Build with -j, and EXE= to contol the output location
    command = ['make', '-j', 'EXE=%s' % (out_path)]

    # Build with CC/CXX= when using a custom compiler
    if compiler:
        comp_flag = ['CC', 'CXX']['++' in compiler]
        command  += ['%s=%s' % (comp_flag, compiler)]

    # Build with EVALFILE= to embed NNUE files
    if net_path:
        command += ['EVALFILE=%s' % (os.path.abspath(net_path).replace('\\', '/'))]

    return command

def select_best_artifact(options, cpu_name, cpu_flags):

    # Step 1. Filter down to our operating system only
    artifacts = [x for x in options.keys() if x.split('-')[1] == platform.system().lower()]

    # Pick betwen various Vector instruction sets that might apply
    has_ssse3  =                all(x in cpu_flags for x in ['SSSE3'])
    has_sse4   = has_ssse3  and all(x in cpu_flags for x in ['SSE41', 'SSE42'])
    has_avx    = has_sse4   and all(x in cpu_flags for x in ['AVX'])
    has_avx2   = has_avx    and all(x in cpu_flags for x in ['AVX2', 'FMA'])
    has_avx512 = has_avx2   and all(x in cpu_flags for x in ['AVX512BW', 'AVX512DQ', 'AVX512F'])
    has_vnni   = has_avx512 and all(x in cpu_flags for x in ['AVX512VNNI'])

    # Filtering system, where we remove everything but the strongest that is available
    selection = [
        (has_vnni  , 'vnni'  ), (has_avx512, 'avx512'), (has_avx2  , 'avx2'  ),
        (has_avx   , 'avx'   ), (has_sse4  , 'sse4'  ), (has_ssse3 , 'ssse3' ),
    ]

    # Step 2. Filter everything but the best Vector instruction set that was available
    for boolean, identifier in selection:
        if boolean and identifier in [x.split('-')[2] for x in artifacts]:
            artifacts = [x for x in artifacts if x.split('-')[2] == identifier]
            break

    # Identify any Ryzen or AMD chip, excluding the 7B12
    ryzen = 'AMD' in cpu_name.upper()
    ryzen = 'RYZEN' in cpu_name.upper() or ryzen
    ryzen = ryzen and '7B12' not in cpu_name.upper()

    # Pick between POPCNT and BMI2/PEXT
    has_popcnt = 'POPCNT' in cpu_flags
    has_bmi2   = 'BMI2' in cpu_flags and not ryzen

    # Filtering system, where we remove everything but the strongest that is available
    selection = [ (has_bmi2, 'pext'), (has_popcnt, 'popcnt') ]

    # Step 3. Filter everything but the best bitop instruction set that was available
    for boolean, identifier in selection:
        if boolean and identifier in [x.split('-')[3] for x in artifacts]:
            artifacts = [x for x in artifacts if x.split('-')[3] == identifier]
            break

    return options[artifacts[0]]


def download_opening_book(book_sha, book_source, book_name):

    book_path = os.path.join('Books', book_name)

    # Datagen workloads might not include a book
    if book_name.upper() == 'NONE':
        return

    # Book might already have been downloaded
    if not os.path.exists(book_path):

        print ('Fetching Opening Book [%s]' % (book_name))

        # Work with temp files and directories until finished extracting
        with tempfile.TemporaryDirectory() as temp_dir:

            # Download the zip file from Github
            zip_path = os.path.join(temp_dir, '%s.zip' % (book_name))
            with open(zip_path, 'wb') as zip_file:
                zip_file.write(requests.get(book_source).content)

            # Unzip the book to a directory
            unzip_path = os.path.join(temp_dir, book_name)
            with zipfile.ZipFile(zip_path, 'r') as zip_file:
                zip_file.extractall(unzip_path)

            # Rename the sole binary
            unzip_root = os.path.join(unzip_path, os.listdir(unzip_path)[0])
            shutil.move(unzip_root, book_path)

    # Verify SHAs match with the server
    with open(book_path) as fin:
        content = fin.read().encode('utf-8')
        sha256  = hashlib.sha256(content).hexdigest()

    # Log SHAs on every workload
    print ('Correct  %s' % (book_sha.upper()))
    print ('Download %s\n' % (sha256.upper()))

    # We have to have the correct SHA to continue
    if book_sha.upper() != sha256.upper():
        os.remove(book_path)
        raise OpenBenchCorruptedBookException('Invalid sha for %s' % (book_name))

def download_network(server, username, password, engine, net_name, net_sha, net_path):

    # Avoid redownloading Network files
    if not os.path.isfile(net_path):

        # Format the API request, including credentials
        print ('Fetching %s (%s) for %s' % (net_name, net_sha, engine))
        endpoint = 'api/networks/%s/%s' % (engine, net_sha)
        request  = credentialed_request(server, username, password, endpoint)

        # Write the content out to the net_path in kb chunks
        with open(net_path, 'wb') as fout:
            for chunk in request.iter_content(chunk_size=1024):
                if chunk: fout.write(chunk)
            fout.flush()

    else:
        print ('Found %s (%s) for %s' % (net_name, net_sha, engine))

    # Check for the first 8 characters of the sha256
    print ('Verifying %s (%s) for %s\n' % (net_name, net_sha, engine))
    with open(net_path, 'rb') as network:
        sha256 = hashlib.sha256(network.read()).hexdigest()[:8]

    # Verify the download and delete partial or corrupted ones
    if net_sha.upper() != sha256.upper():
        os.remove(net_path)
        raise OpenBenchCorruptedNetworkException('Invalid SHA for %s' % (net_name))

def _download_zip_with_fallback(engine, source, branch, headers, target_path):
    """
    Try to download a GitHub archive zip; if the payload is not a zip, retry
    via the GitHub API zipball endpoint. Supports plain repo URLs by
    constructing the archive/zipball for the given branch.
    """
    def save_and_check(resp):
        if resp.status_code != 200:
            return False
        with open(target_path, 'wb') as zip_file:
            zip_file.write(resp.content)
        try:
            with zipfile.ZipFile(target_path, 'r'):
                return True
        except zipfile.BadZipFile:
            return False

    # Normalize branch name
    branch = branch or 'main'

    candidates = []

    # If source already looks like an archive link, try it directly
    candidates.append(source)

    # If source is a repo root, construct archive + api zipball URLs
    try:
        ref = branch
        base = source.split('/archive/')[0]
        if base.endswith('.git'):
            base = base[:-4]
        if 'github.com' in base and '/archive/' not in source:
            api_base = base.replace('https://github.com', 'https://api.github.com/repos')
            # requested branch
            candidates.append(path_join(base, 'archive', f'refs/heads/{ref}.zip'))
            candidates.append(path_join(api_base, 'zipball', ref))
            # common fallback branch
            candidates.append(path_join(base, 'archive', 'refs/heads/master.zip'))
            candidates.append(path_join(api_base, 'zipball', 'master'))
            # default branch from repo metadata, if available
            try:
                meta = requests.get(api_base, headers=headers).json()
                default_ref = meta.get('default_branch', None)
                if default_ref:
                    candidates.append(path_join(base, 'archive', f'refs/heads/{default_ref}.zip'))
                    candidates.append(path_join(api_base, 'zipball', default_ref))
            except Exception:
                pass
        elif 'github.com' in base:
            # Source already had archive path; also try api zipball
            api_base = base.replace('https://github.com', 'https://api.github.com/repos')
            candidates.append(path_join(api_base, 'zipball', ref))
    except Exception:
        pass

    last_resp = None
    for url in candidates:
        try:
            resp = requests.get(url, headers=headers)
            last_resp = resp
            if save_and_check(resp):
                return
        except Exception:
            continue

    # If we reach here, nothing worked
    raise OpenBenchBuildFailedException(
        f'Failed to download zip for {engine} (status {getattr(last_resp, "status_code", "?")})',
        last_resp.text if hasattr(last_resp, 'text') else ''
    )


def download_public_engine(engine, net_path, branch, source, make_path, out_path, compiler=None):

    # Check to see if we already have the binary
    if check_for_engine_binary(out_path):
        print('Found [%s-%s]' % (engine, branch))
        return os.path.basename(check_for_engine_binary(out_path))

    # Work with temp files and directories until finished building
    with tempfile.TemporaryDirectory() as temp_dir:

        print('Building [%s-%s]' % (engine, branch))

        # Optional auth for private repos
        headers = {}
        token = None
        try:
            headers = read_git_credentials(engine)
            print('Using credentials for %s' % engine)
            token = headers.get('Authorization', '').replace('token ', '').strip()
        except Exception:
            pass

        src_path = None
        try:
            # Download the zip file from Github (with fallback)
            zip_path = os.path.join(temp_dir, '%s-tmp' % (engine))
            _download_zip_with_fallback(engine, source, branch, headers, zip_path)

            # Unzip the engine to a directory called <engine>
            unzip_path = os.path.join(temp_dir, engine)
            with zipfile.ZipFile(zip_path, 'r') as zip_file:
                zip_file.extractall(unzip_path)

            # Rename the Root folder for ease of conventions
            unzip_root = os.path.join(unzip_path, os.listdir(unzip_path)[0])
            src_path   = os.path.join(unzip_path, '%s-tmp' % (engine))
            os.rename(unzip_root, src_path)
        except OpenBenchBuildFailedException as dl_error:
            # Fallback: git clone with token if available
            try:
                if token and 'github.com/' in source:
                    owner_repo = source.split('github.com/')[-1].split('/')[0:2]
                    if len(owner_repo) == 2:
                        owner, repo = owner_repo
                        repo = repo.replace('.git', '')
                        clone_url = f'https://x-access-token:{token}@github.com/{owner}/{repo}.git'
                        clone_path = os.path.join(temp_dir, '%s-git' % engine)
                        result = subprocess.run(
                            ['git', 'clone', '--depth', '1', '--branch', branch or 'main', clone_url, clone_path],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE
                        )
                        if result.returncode == 0:
                            src_path = clone_path
                        else:
                            raise OpenBenchBuildFailedException('Git clone failed', result.stderr.decode('utf-8'))
                if src_path is None:
                    raise dl_error
            except Exception as git_error:
                if isinstance(git_error, OpenBenchBuildFailedException):
                    raise git_error
                raise dl_error

        # Prepare the MAKEFILE command
        make_path = os.path.join(src_path, make_path)
        bin_path  = os.path.join(make_path, os.path.basename(out_path))
        make_cmd  = makefile_command(net_path, make_path, os.path.basename(out_path), compiler)

        # Build the engine, which will produce a binary to bin_path, to be moved after
        process     = subprocess.Popen(make_cmd, cwd=make_path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        comp_output = process.communicate()[0].decode('utf-8')

        # Verify that the compilation subprocess did not exit with errors
        if process.returncode:
            message = 'Error during compilation. The logs have been sent to the server'
            raise OpenBenchBuildFailedException(message, comp_output)

        # Move the binary to the proper out_path, account for Windows and cross-drive moves
        if check_for_engine_binary(bin_path):
            shutil.move(check_for_engine_binary(bin_path), os.path.dirname(out_path))

    # Check to see if we have the binary
    if check_for_engine_binary(out_path):
        return os.path.basename(check_for_engine_binary(out_path))

    # Someone should catch this, and possibly report it to the OpenBench server
    message = 'Error during compilation. The logs have been sent to the server'
    raise OpenBenchBuildFailedException(message, comp_output)

def download_private_engine(engine, branch, source, out_path, cpu_name, cpu_flags):

    # Check to see if we already have the binary
    if check_for_engine_binary(out_path):
        print('Found [%s-%s]' % (engine, branch))
        return os.path.basename(check_for_engine_binary(out_path))

    # Pick the best artifact to match this machine
    headers   = read_git_credentials(engine)
    artifacts = requests.get(url=source, headers=headers).json()['artifacts']
    options   = { artifact['name'] : artifact for artifact in artifacts }
    best      = select_best_artifact(options, cpu_name, cpu_flags)

    # Work with temp files and directories until finished extracting
    with tempfile.TemporaryDirectory() as temp_dir:

        print('Fetching [%s-%s]' % (engine, branch))

        # Download the zip file from Github
        zip_path = os.path.join(temp_dir, '%s-tmp' % (engine))
        with open(zip_path, 'wb') as zip_file:
            zip_file.write(requests.get(best['archive_download_url'], headers=headers).content)

        # Unzip the engine to a directory called <engine>
        unzip_path = os.path.join(temp_dir, engine)
        with zipfile.ZipFile(zip_path, 'r') as zip_file:
            zip_file.extractall(unzip_path)

        # Rename the sole binary
        unzip_root = os.path.join(unzip_path, os.listdir(unzip_path)[0])
        shutil.move(unzip_root, out_path)

    # Might not have execution permissions set
    if platform.system() != 'Windows':
        os.system('chmod 777 %s\n' % (out_path))

    # Check to see if we already have the binary
    if check_for_engine_binary(out_path):
        return os.path.basename(check_for_engine_binary(out_path))

    # Someone should catch this, and possibly report it to the OpenBench server
    raise OpenBenchMissingArtifactException(best['name'], artifacts)
