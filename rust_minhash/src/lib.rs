//! Zero-dependency Rust implementation of graphify's MinHash + LSH parameter search.

const MP: u64 = (1u64 << 61) - 1;
const MH: u64 = 0xFFFF_FFFF;

/// RFC 3174 SHA-1 returning the first 4 digest bytes as a little-endian `u32`,
/// matching `struct.unpack("<I", hashlib.sha1(data).digest()[:4])[0]`.
fn sha1_first_u32_le(data: &[u8]) -> u32 {
    let mut h0: u32 = 0x6745_2301;
    let mut h1: u32 = 0xEFCD_AB89;
    let mut h2: u32 = 0x98BA_DCFE;
    let mut h3: u32 = 0x1032_5476;
    let mut h4: u32 = 0xC3D2_E1F0;

    let bit_len = (data.len() as u64).wrapping_mul(8);
    let total_len = (data.len() + 1 + 8).div_ceil(64) * 64;
    let mut padded = Vec::with_capacity(total_len);
    padded.extend_from_slice(data);
    padded.push(0x80);
    padded.resize(total_len - 8, 0);
    padded.extend_from_slice(&bit_len.to_be_bytes());

    let mut w = [0u32; 80];
    for chunk in padded.chunks_exact(64) {
        for i in 0..16 {
            let j = i * 4;
            w[i] = u32::from_be_bytes([chunk[j], chunk[j + 1], chunk[j + 2], chunk[j + 3]]);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }

        let (mut a, mut b, mut c, mut d, mut e) = (h0, h1, h2, h3, h4);
        for (i, &wi) in w.iter().enumerate() {
            let (f, k) = match i {
                0..=19 => ((b & c) | ((!b) & d), 0x5A82_7999u32),
                20..=39 => (b ^ c ^ d, 0x6ED9_EBA1u32),
                40..=59 => ((b & c) | (b & d) | (c & d), 0x8F1B_BCDCu32),
                _ => (b ^ c ^ d, 0xCA62_C1D6u32),
            };
            let temp = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(wi);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = temp;
        }

        h0 = h0.wrapping_add(a);
        h1 = h1.wrapping_add(b);
        h2 = h2.wrapping_add(c);
        h3 = h3.wrapping_add(d);
        h4 = h4.wrapping_add(e);
    }

    u32::from_le_bytes(h0.to_be_bytes())
}

fn lsh_integrate_fp(b: f64, r: f64, lo: f64, hi: f64) -> f64 {
    let n = 128usize;
    let h = (hi - lo) / (n as f64);
    let mut sum = 0.0;
    for i in 0..n {
        let s = lo + (i as f64) * h;
        sum += 1.0 - (1.0 - s.powf(r)).powf(b);
    }
    h * sum
}

fn lsh_integrate_fn(b: f64, r: f64, lo: f64, hi: f64) -> f64 {
    let n = 128usize;
    let h = (hi - lo) / (n as f64);
    let mut sum = 0.0;
    for i in 0..n {
        let s = lo + (i as f64) * h;
        sum += 1.0 - (1.0 - (1.0 - s.powf(r)).powf(b));
    }
    h * sum
}

pub fn optimal_lsh_params_rs(threshold: f64, num_perm: u32) -> (u32, u32) {
    let mut best_err = f64::INFINITY;
    let mut best = (1u32, 1u32);
    for b in 1..=num_perm {
        let max_r = num_perm / b;
        for r in 1..=max_r {
            let bf = b as f64;
            let rf = r as f64;
            let fp = lsh_integrate_fp(bf, rf, 0.0, threshold);
            let fn_val = lsh_integrate_fn(bf, rf, threshold, 1.0);
            let err = 0.5 * fp + 0.5 * fn_val;
            if err < best_err {
                best_err = err;
                best = (b, r);
            }
        }
    }
    best
}

/// Find `(bands, rows)` minimizing weighted FP+FN error. Returns 0 on success, -1 on invalid args.
#[unsafe(no_mangle)]
pub extern "C" fn optimal_lsh_params(
    threshold: f64,
    num_perm: u32,
    out_b: *mut u32,
    out_r: *mut u32,
) -> i32 {
    if out_b.is_null() || out_r.is_null() || num_perm == 0 || !threshold.is_finite() {
        return -1;
    }
    let (b, r) = optimal_lsh_params_rs(threshold, num_perm);
    // SAFETY: caller guarantees `out_b` and `out_r` are valid, aligned writable pointers.
    unsafe {
        *out_b = b;
        *out_r = r;
    }
    0
}

fn update_sketch(hv: u32, a: &[u64], b: &[u64], sketch: &mut [u64]) {
    let hv = hv as u64;
    for j in 0..sketch.len() {
        let phv = (a[j].wrapping_mul(hv).wrapping_add(b[j]) % MP) & MH;
        if phv < sketch[j] {
            sketch[j] = phv;
        }
    }
}

/// Compute `count` MinHash sketches of `num_perm` `u64` values into `out` (`count * num_perm`).
/// `data` holds concatenated UTF-8 bytes; `offsets` has length `count + 1`.
#[unsafe(no_mangle)]
pub extern "C" fn minhash_batch_u64(
    data: *const u8,
    offsets: *const usize,
    count: usize,
    a: *const u64,
    b: *const u64,
    num_perm: usize,
    out: *mut u64,
) -> i32 {
    if count == 0 || num_perm == 0 {
        return 0;
    }
    if offsets.is_null() || a.is_null() || b.is_null() || out.is_null() {
        return -1;
    }
    // SAFETY: caller provides `offsets` of length `count + 1`, `a`/`b` of length `num_perm`,
    // `out` of length `count * num_perm`, and `data` covering `offsets[count]` bytes.
    let (offsets_s, a_s, b_s, out_s) = unsafe {
        (
            std::slice::from_raw_parts(offsets, count + 1),
            std::slice::from_raw_parts(a, num_perm),
            std::slice::from_raw_parts(b, num_perm),
            std::slice::from_raw_parts_mut(out, count * num_perm),
        )
    };
    let total_bytes = offsets_s[count];
    let data_s = if total_bytes == 0 {
        &[][..]
    } else {
        if data.is_null() {
            return -1;
        }
        unsafe { std::slice::from_raw_parts(data, total_bytes) }
    };

    let mut stripped = String::new();
    let mut chars = Vec::new();
    let mut shingle_buf = String::with_capacity(16);

    for idx in 0..count {
        let start = offsets_s[idx];
        let end = offsets_s[idx + 1];
        if end < start || end > total_len_guard(total_bytes) {
            return -1;
        }
        let text = std::str::from_utf8(&data_s[start..end]).unwrap_or("");
        let sketch = &mut out_s[idx * num_perm..(idx + 1) * num_perm];
        sketch.fill(MH);

        stripped.clear();
        for ch in text.chars() {
            if ch != ' ' {
                stripped.push(ch);
            }
        }
        chars.clear();
        chars.extend(stripped.chars());

        if chars.len() < 3 {
            let hv = sha1_first_u32_le(stripped.as_bytes());
            update_sketch(hv, a_s, b_s, sketch);
        } else {
            for win in chars.windows(3) {
                shingle_buf.clear();
                shingle_buf.push(win[0]);
                shingle_buf.push(win[1]);
                shingle_buf.push(win[2]);
                let hv = sha1_first_u32_le(shingle_buf.as_bytes());
                update_sketch(hv, a_s, b_s, sketch);
            }
        }
    }
    0
}

#[inline(always)]
fn total_len_guard(total_bytes: usize) -> usize {
    total_bytes
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sha1_matches_standard_vectors() {
        // SHA1("") = da39a3ee 5e6b4b0d ... -> LE u32 of first 4 bytes: 0xeea339da
        assert_eq!(sha1_first_u32_le(b""), 0xEEA3_39DA);
        // SHA1("abc") = a9993e36 4706816a ... -> LE u32 of first 4 bytes: 0x363e99a9
        assert_eq!(sha1_first_u32_le(b"abc"), 0x363E_99A9);
    }

    #[test]
    fn optimal_lsh_params_returns_valid_pair() {
        let (b, r) = optimal_lsh_params_rs(0.5, 128);
        assert!(b >= 1 && r >= 1 && b * r <= 128);
        let mut ob = 0u32;
        let mut or = 0u32;
        assert_eq!(optimal_lsh_params(0.5, 128, &mut ob, &mut or), 0);
        assert_eq!((ob, or), (b, r));
        assert_eq!(optimal_lsh_params(0.5, 128, std::ptr::null_mut(), &mut or), -1);
    }

    #[test]
    fn batch_sketches_handle_empty_short_unicode_and_spaces() {
        let texts = ["", "ab", "graph extractor", "graphextractor", "हिंदी"];
        let mut data = Vec::new();
        let mut offsets = vec![0usize];
        for t in texts {
            data.extend_from_slice(t.as_bytes());
            offsets.push(data.len());
        }
        let a = [3u64, 7, 11, 19];
        let b = [5u64, 13, 17, 23];
        let mut out = vec![0u64; texts.len() * 4];
        let rc = minhash_batch_u64(
            data.as_ptr(),
            offsets.as_ptr(),
            texts.len(),
            a.as_ptr(),
            b.as_ptr(),
            4,
            out.as_mut_ptr(),
        );
        assert_eq!(rc, 0);
        // "graph extractor" and "graphextractor" must match identically.
        assert_eq!(&out[8..12], &out[12..16]);
        // Empty and non-empty differ.
        assert_ne!(&out[0..4], &out[4..8]);
    }
}
