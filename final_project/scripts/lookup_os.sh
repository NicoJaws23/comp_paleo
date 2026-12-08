#| label: bash-lookup-os
#| eval: false
#!/usr/bin/env bash
# lookup_os.sh - find Avistaje and Focal Sample IDs for an observer sample.
# This code can be used in four different ways. With each method, the user must always specify the database first.
# After specifying the database, the user can specify either an observer name, an observer sample number, or both. 
# The user can also specify an export directory to save the focal data records as CSV files. Here are examples 
# of each variable:
#   DATABASE  e.g. ppgbd.sqlite        OBSERVER  part of a first or last name, any case (quote full names)
#   SAMPLE    13350 or OS13350         EXPORT_DIR  folder for the CSV files (OBSERVER SAMPLE EXPORT_DIR also works) 
# The following are the four different ways to use this code:
#############################################################################################################################
# Usage 1, List Individual Observer Sample IDs: If the user knows the name of a specific observer they can enter first name, 
# last name, or full name of the observer after specifying the database. The resulting output will be a list of all the 
# observer sample IDs associated with that observer. See below:
#   ./lookup_os.sh DATABASE OBSERVER              list an observer's samples
#############################################################################################################################
# Usage 2, List Avistaje and Focal Sample IDs: If the user knows the observer sample they want to look up, they can enter 
# the observer sample number, either with or without the "OS" prefix, after specifying the database. The resulting output 
# will be a list of all the Avistaje and Focal Sample IDs associated with that observer sample. See below:
#   ./lookup_os.sh DATABASE SAMPLE                show a sample's avistajes and focal samples
#############################################################################################################################
# Usage 3, Check Observer Sample against Observer Name: If the user wants to check if a specific observer sample belongs to a 
# specific observer, they can enter the observer name and observer sample number after specifying the database. The resulting 
# output will be a list of all the Avistaje and Focal Sample IDs associated with that observer sample, along with a warning 
# if the observer sample does not belong to the specified observer. See below:
#   ./lookup_os.sh DATABASE OBSERVER SAMPLE  # sample, checked against observer
#############################################################################################################################
# Usage 4, Export Focal Data Records to CSV: If the user wants to export all focal data records for a specific observer sample,
# they can use the the observer sample number followed by the directory where they want to save the focal data records as a 
# CSV file. See below:
#   ./lookup_os.sh DATABASE SAMPLE EXPORT_DIR     also save its focal data as CSV files in EXPORT_DIR
#############################################################################################################################
set -euo pipefail

usage() {
  cat <<EOF
Usage: ./lookup_os.sh DATABASE OBSERVER_and_or_SAMPLE [EXPORT_DIR]

  ./lookup_os.sh ppgbd.sqlite Abondano           list an observer's sample numbers
  ./lookup_os.sh ppgbd.sqlite 13350              show a sample's avistajes and focal samples
  ./lookup_os.sh ppgbd.sqlite Abondano 13350     check that the sample belongs to that observer
  ./lookup_os.sh ppgbd.sqlite 13350 exports      also save its focal data as CSV files in exports/

OBSERVER can be a first name, last name, or part of either. Case does not matter.
Put full names in quotes, e.g. "Johanna Paez". A sample number can be 13350 or OS13350.
EOF
  exit "${1:-1}"
}
case "${1:-}" in -h|--help) usage 0 ;; esac
[[ $# -ge 2 ]] || usage                 # run with no (or too few) inputs: show the usage and stop

# Parse the command line arguments. The first argument is always the database. The second 
# argument can be either an observer name or a sample number. If the second argument is 
# a sample number, then the third argument can be an export directory. If the second 
# argument is an observer name, then the third argument can be a sample number and 
# the fourth argument can be an export directory.
DB=${1:-}
if [[ ${2:-} =~ ^([Oo][Ss])?[0-9]+$ ]]; then
  OBS="" OS=$2 EXPORT_DIR=${3:-}
else
  OBS=${2:-} OS=${3:-} EXPORT_DIR=${4:-}
fi
[[ -f "$DB" ]]     || { echo "Database not found: '$DB'" >&2; usage; }
[[ -n "$OBS$OS" ]] || { echo "Give an observer, a sample number, or both." >&2; usage; }
[[ -z "$OS" || "$OS" =~ ^([Oo][Ss])?[0-9]+$ ]] || { echo "Sample must be a number like 13350 or OS13350, not '$OS'." >&2; usage; }

esc() { printf "%s" "${1//\'/\'\'}"; }                 # double single quotes so a name like O'Brien is safe in SQL
q() { sqlite3 -readonly -header -column "$DB" "$1"; }  # run a query and print it as a table

# Observer only: list their samples
if [[ -z "$OS" ]]; then
  WHERE="os.Observer LIKE '%$(esc "$OBS")%'"
  n=$(sqlite3 -readonly "$DB" "SELECT COUNT(*) FROM observer_samples os WHERE $WHERE;")
  if [[ "$n" -eq 0 ]]; then
    echo "No observer samples found for '$OBS'. Observers in the database:" >&2
    sqlite3 -readonly "$DB" "SELECT DISTINCT Observer FROM observer_samples WHERE Observer IS NOT NULL ORDER BY 1;" | sed 's/^/  /' >&2
    exit 1
  fi
  echo "$n observer sample(s) for '$OBS'. Re-run with one of these sample numbers to see details."
  echo
  q "SELECT os.Obs_Sample_ID, os.Observer, os.Date,
            COUNT(DISTINCT a.Avistaje_ID) AS Avistajes, COUNT(DISTINCT fs.Focal_Sample_ID) AS Focal_Samples
     FROM observer_samples os
     LEFT JOIN avistajes a      ON a.Obs_Sample_ID = os.Obs_Sample_ID
     LEFT JOIN focal_samples fs ON fs.Avistaje_ID  = a.Avistaje_ID
     WHERE $WHERE GROUP BY os.Obs_Sample_ID ORDER BY os.Date, os.Obs_Sample_ID;"
  exit 0
fi

# Sample number: accept 13350, OS13350 or os13350 
OS="OS${OS#[Oo][Ss]}"
found=$(sqlite3 -readonly "$DB" "SELECT Obs_Sample_ID || '|' || COALESCE(Observer,'')
        FROM observer_samples WHERE Obs_Sample_ID = '$(esc "$OS")' COLLATE NOCASE;")
[[ -n "$found" ]] || { echo "Observer sample '$OS' not found in observer_samples." >&2; exit 1; }
OS=${found%%|*}; owner=${found#*|}
if [[ -n "$OBS" && "${owner,,}" != *"${OBS,,}"* ]]; then
  echo "Warning: sample $OS belongs to '$owner', not '$OBS'. Showing it anyway." >&2
fi

q "SELECT Obs_Sample_ID, Observer, Date FROM observer_samples WHERE Obs_Sample_ID = '$(esc "$OS")';"
echo
rows=$(q "SELECT a.Avistaje_ID, a.Taxon, a.\"Group\" AS Grp, fs.Focal_Sample_ID, fs.Focal_Animal
          FROM avistajes a LEFT JOIN focal_samples fs ON fs.Avistaje_ID = a.Avistaje_ID
          WHERE a.Obs_Sample_ID = '$(esc "$OS")' ORDER BY a.Avistaje_ID, fs.Focal_Sample_ID;")
echo "${rows:-(no avistajes recorded for $OS)}"

# Optional export: every focal data record for this sample
if [[ -n "$EXPORT_DIR" ]]; then
  mkdir -p "$EXPORT_DIR"
  echo
  saved=0
  for t in focal_data_atelines focal_data_monogamous; do
    out="$EXPORT_DIR/${OS}_${t}.csv"
    sqlite3 -readonly -header -csv "$DB" "SELECT os.Obs_Sample_ID, a.Avistaje_ID, a.\"Group\" AS \"Group\", fs.Focal_Animal, d.*
        FROM observer_samples os
        JOIN avistajes a      ON a.Obs_Sample_ID = os.Obs_Sample_ID
        JOIN focal_samples fs ON fs.Avistaje_ID  = a.Avistaje_ID
        JOIN $t d             ON d.Focal_Sample_ID = fs.Focal_Sample_ID
        WHERE os.Obs_Sample_ID = '$(esc "$OS")'
        ORDER BY a.Avistaje_ID, fs.Focal_Sample_ID, d.Focal_Data_ID;" > "$out"
    if [[ $(wc -l < "$out") -gt 1 ]]; then echo "Wrote $out"; saved=1; else rm "$out"; fi   # header only = no records
  done
  [[ "$saved" -eq 1 ]] || echo "No focal data records found for $OS; nothing exported."
fi