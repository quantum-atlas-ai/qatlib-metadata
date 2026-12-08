"""Package an already verified Metadata release reader tree."""
from argparse import ArgumentParser
from pathlib import Path
import json
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"python"))
from qatlib_metadata.export import package_reader_archive

def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(package_reader_archive(args.receipt,args.out),indent=2))

if __name__=="__main__":main()
