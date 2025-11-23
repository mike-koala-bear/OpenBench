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

# The sole purpose of this module is to invoke run_benchmark().
#
#   - binary   : Relative path to, and including, the Binary File
#   - network  : Relative path to a private engine's Network File, or None
#   - private  : True or False; Private NNUE engines require special care
#   - threads  : Number of concurrent benches to run
#   - sets     : Number of times to repeat this experiment
#   - expected : None, or an expected value, which if not matched raises Exceptions
#
# run_benchmark() may raise utils.OpenBenchBadBenchException.
# An associated error message, including the binary name, is included

import multiprocessing
import os
import queue
import re
import subprocess
import sys

## Local imports must only use "import x", never "from x import ..."

import utils

# Some engines on slower machines can exceed 120s; allow a longer window.
# Allow a shorter bench run when needed to avoid long hangs. Adjust via env if desired.
MAX_BENCH_TIME_SECONDS = int(os.environ.get('OPENBENCH_BENCH_TIMEOUT', '120'))
# FlintCore's default bench suite is deep and can time out; allow a lighter, depth-limited probe.
FLINTCORE_BENCH_DEPTH = max(1, int(os.environ.get('FLINTCORE_BENCH_DEPTH', '8')))
# Bound FlintCore bench by time as well to avoid hangs on slow machines.
FLINTCORE_BENCH_TIME_MS = max(0, int(os.environ.get('FLINTCORE_BENCH_TIME_MS', '2000')))

def parse_stream_output(stream):

    nps = bench = None # Search through output Stream
    for line in stream.decode('ascii').strip().split('\n')[::-1]:

        # Convert non alpha-numerics to spaces
        line = re.sub(r'[^a-zA-Z0-9 ]+', ' ', line)

        # Multiple methods, including Ethereal and Stockfish
        nps_pattern   = r'(\d+\s+nps)|(nps\s+\d+)|(nodes second\s+\d+)'
        bench_pattern = r'(\d+\s+nodes)|(nodes\s+\d+)|(nodes searched\s+\d+)'

        # Search for and set only once the NPS and Bench values
        re_nps = re.search(nps_pattern, line, re.IGNORECASE)
        re_bench = re.search(bench_pattern, line, re.IGNORECASE)

        # Set, but don't override
        if re_nps: nps = nps if nps else re_nps.group()
        if re_bench: bench = bench if bench else re_bench.group()

    # Parse out the integer portion from our matches
    nps   = int(re.search(r'\d+', nps  ).group()) if nps   else None
    bench = int(re.search(r'\d+', bench).group()) if bench else None
    return (bench, nps)

def single_core_bench(binary, network, private, outqueue):

    engine_name = os.path.basename(binary).lower()
    is_flintcore = 'flintcore' in engine_name

    # Default: run the engine's built-in bench. FlintCore gets a faster, depth-limited UCI probe.
    cmd = ['./%s' % (binary)]
    if is_flintcore:
        commands = ['uci', 'isready']
        if network:
            # Prefer FlintCore's NNUEPath, but also pass EvalFile for compatibility with older builds.
            commands.append('setoption name NNUEPath value %s' % (network))
            commands.append('setoption name EvalFile value %s' % (network))
            commands.append('isready')
        commands.append('setoption name Hash value 16')
        commands.append('position startpos')
        # Prefer a short, time-bounded search; fall back to a shallow depth if time is zero.
        if FLINTCORE_BENCH_TIME_MS > 0:
            commands.append('go movetime %d' % (FLINTCORE_BENCH_TIME_MS))
        else:
            commands.append('go depth %d' % (FLINTCORE_BENCH_DEPTH))
        commands.append('quit')
    else:
        commands = []
        if network and private:
            commands.append('setoption name EvalFile value %s' % (network))
        commands.extend(['bench', 'quit'])

    payload = ('\n'.join(commands) + '\n').encode('ascii')

    try:
        process = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
        stdout, _ = process.communicate(input=payload, timeout=MAX_BENCH_TIME_SECONDS)
        outqueue.put(parse_stream_output(stdout))

    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        outqueue.put((None, None))

    except: # Signal an error with (None, None)
        outqueue.put((None, None))

def multi_core_bench(binary, network, private, threads):

    outqueue = multiprocessing.Queue()

    processes = [
        multiprocessing.Process(
            target=single_core_bench, args=(binary, network, private, outqueue))
        for ii in range(threads)
    ]

    for process in processes:
        process.start()

    try: # Every process deposits exactly one result into the Queue
        return [outqueue.get(timeout=MAX_BENCH_TIME_SECONDS) for ii in range(threads)]

    except queue.Empty: # Force kill the engine, thus causing the processes to finish
        utils.kill_process_by_name(binary)
        raise utils.OpenBenchBadBenchException('[%s] Bench Exceeded Max Duration' % (binary))

    finally: # Join everything to avoid zombie processes
        for process in processes:
            process.join()

def run_benchmark(binary, network, private, threads, sets, expected=None):

    engine = os.path.basename(binary)

    benches, speeds = [], []
    for ii in range(sets):
        for bench, speed in multi_core_bench(binary, network, private, threads):
            benches.append(bench); speeds.append(speed)

    if len(set(benches)) != 1:
        raise utils.OpenBenchBadBenchException('[%s] Non-Deterministic Benches' % (engine))

    if None in benches or None in speeds:
        raise utils.OpenBenchBadBenchException('[%s] Failed to Execute Benchmark' % (engine))

    if expected and expected != benches[0]:
        raise utils.OpenBenchBadBenchException('[%s] Wrong Bench: %d' % (engine, benches[0]))

    return sum(speeds) // len(speeds), benches[0]
