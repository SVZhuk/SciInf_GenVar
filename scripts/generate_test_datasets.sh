#!/usr/bin/env bash
# Build files for trying the upload and analysis endpoints by hand: small synthetic samples,
# slices of real public ClinVar and 1000 Genomes releases, VCF and ClinVar files that overlap so
# annotation has matches, and files the API must reject with 422.
#
# Usage: scripts/generate_test_datasets.sh [output_dir]   (default: datasets/, git-ignored)
#        FORCE=1 scripts/generate_test_datasets.sh        (download again even if a file exists)
# Needs: curl, gzip, awk, sort; bcftools for the 1000 Genomes slice (sudo apt install bcftools).
# The overlap files stream the full ClinVar summary once (about 400 MB, never stored).
# All data is public and consented, safe to use in class. Never commit the output.

set -euo pipefail

CLINVAR_SUMMARY_URL=https://ftp.ncbi.nlm.nih.gov/pub/clinvar/tab_delimited/variant_summary.txt.gz
CLINVAR_VCF_URL=https://ftp.ncbi.nlm.nih.gov/pub/clinvar/vcf_GRCh38/clinvar.vcf.gz
KG_CHR22_URL=https://ftp.1000genomes.ebi.ac.uk/vol1/ftp/release/20130502/ALL.chr22.phase3_shapeit2_mvncall_integrated_v5b.20130502.genotypes.vcf.gz
KG_REGION=22:29000000-29300000 # GRCh37, around CHEK2: common variants with ClinVar entries
CLINVAR_ROWS=20000
CLINVAR_VCF_LINES=5000
MATCHED_ROWS=300

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
out=$(realpath -m "${1:-$repo_root/datasets}")
mkdir -p "$out"
cd "$out"

log() { printf '%s\n' "$*" >&2; }

# True when the file must be (re)built.
needed() {
    if [[ -s $1 && ${FORCE:-0} != 1 ]]; then
        log "skip    $1 (exists; FORCE=1 to rebuild)"
        return 1
    fi
    log "build   $1"
}

# First N lines of a remote gzip file. head closes the pipe early, which kills curl and gunzip
# with SIGPIPE, so the pipeline status is head's alone and the line count is checked instead.
head_of_remote_gz() {
    local url=$1 lines=$2 target=$3
    (set +o pipefail; curl -fsL "$url" | gunzip -c | head -n "$lines") >"$target.part"
    if [[ $(wc -l <"$target.part") -ne $lines ]]; then
        rm -f "$target.part"
        log "error   could not read $url; if it moved, browse its parent folder"
        return 1
    fi
    mv "$target.part" "$target"
}

# Full ClinVar summary to the simplified 12-column format, columns picked by name. Start and Stop
# are the VCF position and span (PositionVCF, ReferenceAlleleVCF) when the row has them: ClinVar's
# own Start is the HGVS position, which differs for indels, and the app reads the position of the
# simplified format from Start.
to_simplified() {
    awk -F'\t' -v OFS='\t' '
        NR == 1 {
            sub(/^#/, "")
            for (i = 1; i <= NF; i++) c[$i] = i
            n = split("AlleleID Type Name GeneSymbol ClinicalSignificance ReviewStatus Assembly Chromosome Start Stop ReferenceAlleleVCF AlternateAlleleVCF", k, " ")
            print "#" k[1], k[2], k[3], k[4], k[5], k[6], k[7], k[8], k[9], k[10], k[11], k[12]
            next
        }
        {
            pos = $c["PositionVCF"]; ref = $c["ReferenceAlleleVCF"]
            if (pos ~ /^[1-9][0-9]*$/ && ref ~ /^[ACGTN]+$/) {
                $c["Start"] = pos
                $c["Stop"] = pos + length(ref) - 1
            }
            line = ""
            for (j = 1; j <= n; j++) line = line (j > 1 ? OFS : "") $c[k[j]]
            print line
        }' "$1" >"$2"
}

# Keys (assembly TAB chrom:pos:ref:alt, no chr prefix) of the ALT alleles of a VCF.
vcf_keys() {
    local assembly=$1 vcf=$2
    gunzip -cf "$vcf" | awk -F'\t' -v a="$assembly" '
        !/^#/ {
            sub(/^chr/, "", $1)
            n = split($5, alts, ",")
            for (i = 1; i <= n; i++) if (alts[i] ~ /^[ACGTN]+$/) print a "\t" $1 ":" $2 ":" $4 ":" alts[i]
        }'
}

# 1. Small synthetic VCF, same records as tests/samples.py: three variants, one multi-allelic line.
if needed calls.vcf; then
    printf '##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n%s\n%s\n' \
        $'chr1\t100\trs1\tA\tG\t50\tPASS\tAF=0.25;DP=10' \
        $'chr2\t200\t.\tC\tT,A\t.\t.\tAF=0.1,0.2;DB' >calls.vcf
fi
if needed calls.vcf.gz; then
    gzip -c calls.vcf >calls.vcf.gz
fi

# 2. Real ClinVar summary (full format): header plus the first rows, then the 12-column
# simplified format picked from it by column name. Rows without coordinates count as invalid.
if needed variant_summary_head.txt; then
    head_of_remote_gz "$CLINVAR_SUMMARY_URL" $((CLINVAR_ROWS + 1)) variant_summary_head.txt
fi
if needed clinvar_simplified.tsv; then
    to_simplified variant_summary_head.txt clinvar_simplified.tsv
fi

# 2b. VCF built from real GRCh38 ClinVar rows, so annotation has known matches. CHROM gets a chr
# prefix (the app must normalise it); QUAL and AF are generated from the row number so every
# filter, the summary and the high-risk report have hits. Decoys must stay unannotated: every
# 10th row gets a second record with an ALT that ClinVar does not list there, plus two
# reference-only lines.
if needed clinvar_matched.vcf; then
    awk -F'\t' -v OFS='\t' -v max="$MATCHED_ROWS" '
        FNR == 1 { sub(/^#/, ""); for (i = 1; i <= NF; i++) c[$i] = i; next }
        $c["Assembly"] != "GRCh38" { next }
        { key = $c["Chromosome"] ":" $c["PositionVCF"] ":" $c["ReferenceAlleleVCF"] ":" $c["AlternateAlleleVCF"] }
        FNR == NR { known[key]; next }
        rows >= max || key in seen { next }
        $c["PositionVCF"] !~ /^[1-9][0-9]*$/ || $c["ReferenceAlleleVCF"] !~ /^[ACGTN]+$/ { next }
        $c["AlternateAlleleVCF"] !~ /^[ACGTN]+$/ { next }
        {
            seen[key]; rows++
            chrom = $c["Chromosome"]; pos = $c["PositionVCF"]; ref = $c["ReferenceAlleleVCF"]
            rs = $c["RS# (dbSNP)"]
            id = rs ~ /^[1-9][0-9]*$/ ? "rs" rs : "."
            qual = 5 + (rows * 37) % 246
            af = sprintf("%.2f", 0.01 + ((rows * 29) % 99) / 100)
            name = chrom == "MT" ? "chrM" : "chr" chrom
            print name, pos, id, ref, $c["AlternateAlleleVCF"], qual, "PASS", "AF=" af
            if (rows % 10 == 0) {
                split("A C G T", bases, " ")
                for (b = 1; b <= 4; b++) {
                    decoy = chrom ":" pos ":" ref ":" bases[b]
                    if (bases[b] != ref && !(decoy in known)) {
                        print name, pos, ".", ref, bases[b], qual, "PASS", "AF=" af
                        decoys++
                        break
                    }
                }
            }
        }
        END {
            print "chr1", 1, ".", "N", ".", 10, ".", "."
            print "chr2", 1, ".", "N", ".", 10, ".", "."
            printf "expected clinvar_matched.vcf: %d GRCh38 matches, %d unmatched records\n", rows, decoys + 2 >"/dev/stderr"
        }' variant_summary_head.txt variant_summary_head.txt >clinvar_matched.body
    {
        printf '##fileformat=VCFv4.2\n##INFO=<ID=AF,Number=A,Type=Float,Description="Allele frequency">\n'
        printf '#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n'
        sort -t$'\t' -k1,1V -k2,2n clinvar_matched.body
    } >clinvar_matched.vcf
    rm -f clinvar_matched.body
fi
if needed clinvar_matched.vcf.gz; then
    gzip -c clinvar_matched.vcf >clinvar_matched.vcf.gz
fi

# 3. Real VCF with AF (1000 Genomes phase 3, GRCh37): one chr22 region, sample columns dropped.
# bcftools reads the remote index, so only the region is downloaded.
if command -v bcftools >/dev/null; then
    if needed 1kg_chr22_small.vcf.gz; then
        if ! bcftools view -G -r "$KG_REGION" -Oz -o 1kg_chr22_small.vcf.gz "$KG_CHR22_URL"; then
            rm -f 1kg_chr22_small.vcf.gz
            log "skip    1kg_chr22_small.vcf.gz (bcftools cannot read the remote file; a build without libcurl has no https support)"
        fi
        rm -f "$(basename "$KG_CHR22_URL").tbi"
    fi
else
    log "skip    1kg_chr22_small.vcf.gz (bcftools not installed: sudo apt install bcftools)"
fi

# 4. VCF without an AF key (ClinVar VCF has AF_ESP, AF_EXAC, AF_TGP only): every row gets af null.
if needed clinvar_head.vcf.gz; then
    head_of_remote_gz "$CLINVAR_VCF_URL" "$CLINVAR_VCF_LINES" clinvar_head.vcf
    gzip -f clinvar_head.vcf
fi

# 5. Real ClinVar rows at the positions of the real VCFs: the full summary is streamed once and
# only the GRCh38 rows of clinvar_head.vcf.gz and the GRCh37 rows of the 1000 Genomes slice are
# kept, matched on chromosome, VCF position and VCF alleles.
if needed clinvar_overlap_full.txt; then
    vcf_keys GRCh38 clinvar_head.vcf.gz >overlap.keys
    if [[ -s 1kg_chr22_small.vcf.gz ]]; then
        vcf_keys GRCh37 1kg_chr22_small.vcf.gz >>overlap.keys
    fi
    curl -fsL "$CLINVAR_SUMMARY_URL" | gunzip -c | awk -F'\t' -v keys=overlap.keys '
        BEGIN { while ((getline line <keys) > 0) want[line] }
        NR == 1 { print; h = $0; sub(/^#/, "", h); n = split(h, names, "\t"); for (i = 1; i <= n; i++) c[names[i]] = i; next }
        {
            key = $c["Assembly"] "\t" $c["Chromosome"] ":" $c["PositionVCF"] ":" $c["ReferenceAlleleVCF"] ":" $c["AlternateAlleleVCF"]
            if (key in want) {
                print
                if (!(key in found)) { found[key]; per[$c["Assembly"]]++ }
            }
        }
        END {
            printf "expected clinvar_head.vcf.gz (GRCh38): %d matches; 1kg_chr22_small.vcf.gz (GRCh37): %d matches\n", per["GRCh38"], per["GRCh37"] >"/dev/stderr"
        }' >clinvar_overlap_full.part
    rm -f overlap.keys
    if [[ $(wc -l <clinvar_overlap_full.part) -lt 2 ]]; then
        rm -f clinvar_overlap_full.part
        log "error   no ClinVar row matched the real VCFs"
        exit 1
    fi
    mv clinvar_overlap_full.part clinvar_overlap_full.txt
fi
if needed clinvar_overlap_simplified.tsv; then
    to_simplified clinvar_overlap_full.txt clinvar_overlap_simplified.tsv
fi

# Files the API must reject with 422.
mkdir -p rejected
if needed rejected/calls.txt; then
    cp calls.vcf rejected/calls.txt # wrong extension
fi
if needed rejected/fake.vcf.gz; then
    cp calls.vcf rejected/fake.vcf.gz # .gz name, plain text content
fi
if needed rejected/bad_af.vcf; then
    # two ALT alleles, one AF value
    printf '##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\nchr1\t1\t.\tA\tG,T\t.\t.\tAF=0.5\n' \
        >rejected/bad_af.vcf
fi

log "done    $out"
ls -lh "$out" "$out/rejected" >&2
