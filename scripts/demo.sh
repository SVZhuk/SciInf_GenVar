#!/usr/bin/env bash
# End-to-end demo against a running app: create a project, upload a VCF and a ClinVar file,
# annotate the VCF, then query annotated variants, the summary and the high-risk report.
#
# Usage: scripts/demo.sh                 (API defaults to http://localhost:8000/api/v1)
#        API=http://host:8000/api/v1 DATA=/path/to/datasets scripts/demo.sh
# Needs: curl, jq, sha256sum and the files of scripts/generate_test_datasets.sh. Each run makes a new
# project.

set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
API=${API:-http://localhost:8000/api/v1}
DATA=${DATA:-$repo_root/datasets}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"

step() { printf '\n=== %s\n' "$*"; }

sha256() { sha256sum "$1" | cut -d" " -f1; }

step "1. Create project"
curl -sf -X POST "$API/projects/" -H 'Content-Type: application/json' \
  -d "{\"name\":\"demo $(date -u +%Y%m%dT%H%M%S)\",\"lead_scientist\":\"demo\",\"description\":\"VCF + ClinVar annotation demo\"}" \
  -o project.json
jq . project.json
PID=$(jq -r .project_id project.json)

step "2. Upload VCF clinvar_matched.vcf.gz"
curl -s -D - -o vcf.json -H "X-Checksum-SHA256: $(sha256 "$DATA/clinvar_matched.vcf.gz")" \
  -F "file=@$DATA/clinvar_matched.vcf.gz" "$API/projects/$PID/vcf/" | grep -iE '^(HTTP|location)'
jq . vcf.json
VID=$(jq -r .vcf_file_id vcf.json)

step "3. Upload annotation clinvar_simplified.tsv"
curl -s -D - -o ann.json -H "X-Checksum-SHA256: $(sha256 "$DATA/clinvar_simplified.tsv")" \
  -F "file=@$DATA/clinvar_simplified.tsv" "$API/projects/$PID/annotation/" | grep -iE '^(HTTP|location)'
jq . ann.json

step "4. Stored files"
curl -sf "$API/projects/$PID/vcf/$VID?limit=3" | jq '{filename, variant_count: (.variant_count // null), first_variants: .variants}'
curl -sf "$API/projects/$PID/annotation/" | jq .

step "5. Annotate (GRCh38)"
curl -sf -X POST "$API/analysis/$VID/annotate?assembly=GRCh38" | jq .

step "6a. Pathogenic variants"
curl -sf "$API/analysis/$VID/variants?significance=Pathogenic&limit=3" | jq .
step "6b. Variants with AF >= 0.9 and QUAL >= 200"
curl -sf "$API/analysis/$VID/variants?min_af=0.9&min_quality=200&limit=3" | jq '.[] | {chrom, pos, ref, alt, qual, af, annotations}'

step "7. Summary"
curl -sf "$API/analysis/$VID/summary" | jq .

step "8. High-risk variants (QUAL >= 100, AF >= 0.1)"
curl -sf "$API/analysis/$VID/high-risk-variants?min_qual=100&min_af=0.1&limit=5" | jq '.[] | {chrom, pos, ref, alt, qual, af, annotations}'

step "9. Rejected upload (two ALT alleles, one AF value)"
curl -s -w '%{http_code}\n' -F "file=@$DATA/rejected/bad_af.vcf" "$API/projects/$PID/vcf/"

step "10. Rejected upload (checksum does not match the file)"
curl -s -w '%{http_code}\n' -H "X-Checksum-SHA256: $(printf '0%.0s' {1..64})" \
  -F "file=@$DATA/clinvar_simplified.tsv" "$API/projects/$PID/annotation/"

echo; echo "PID=$PID VID=$VID"
