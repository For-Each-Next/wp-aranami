/** Display grouped measurements with a thin space and a decimal point. */
const numberFormats = [0, 1, 2].map(digits => new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
}));

export function groupedNumber(value, decimals = 0) {
    return numberFormats[decimals].format(value).replaceAll(",", "\u2009");
}

/** Match the whole decimal-kilobyte labels in the native page. */
export function kilobyteLabel(bytes) {
    return bytes == null ? "—" : groupedNumber(Math.ceil(bytes / 1000));
}
