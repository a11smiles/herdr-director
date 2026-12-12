"""Forward this project entry to the selected process release."""
import os
from pathlib import Path
import sys

if __name__=="__main__":
    client=Path("/run/process-kit/bin/process")
    if not client.is_file():
        client=Path.home()/".process/bin/process"
    try:
        os.execv(client,[str(client),"entry","director_guards.py",*sys.argv[1:]])
    except OSError as error:
        sys.exit("director_guards.py: "+str(error))
