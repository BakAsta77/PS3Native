// SELF decryptor CLI. Core extract() from Mauryln/Bakugan-Battle-Brawlers-iOS-recomp docs/self.mjs (MIT, Copyright (c) 2026 Mauryln); CLI wrapper added by PS3Native.
// Browser port of BakuganInstaller/SelfExtract.cs. Only accept the iOS runner's ELF.
const size = 7144736
const digest = '2bfd1732128fa58cfbc2f1c76b46f78dfc97c0ac9bc87a2f9176bf005a06aba1'
const invalid = 'Invalid or unsupported EBOOT. Use the European BLES00758 disc dump.'
const check = condition => { if (!condition) throw Error(invalid) }
const view = bytes => new DataView(bytes.buffer, bytes.byteOffset, bytes.length)
const offset = (v, at) => Number(v.getBigUint64(at))

async function sha256(bytes) {
    const hash = await crypto.subtle.digest('SHA-256', bytes)
    return Array.from(new Uint8Array(hash), x => x.toString(16).padStart(2, '0')).join('')
}

async function matches(bytes) {
    return bytes.length === size && await sha256(bytes) === digest
}

async function ctr(bytes, raw, counter) {
    const key = await crypto.subtle.importKey('raw', raw, 'AES-CTR', false, ['decrypt'])
    return new Uint8Array(await crypto.subtle.decrypt({name:'AES-CTR', counter, length:128}, key, bytes))
}

// RPCS3's public APP table is data only. Pin both the revision and content.
// The request is constant: no disc names, hashes or bytes are sent.
const tableUrl = 'https://raw.githubusercontent.com/RPCS3/rpcs3/4e688e77212368e439317dfe913fb58ff9a1a10e/rpcs3/Crypto/key_vault.cpp'
const tableHash = 'a2947ff6b681258c198552ec6344e16685e2df649018206daa3f41a0a1aadbd7'
const retailHash = '9c3e5a1ec3ccb80d2bf8e9c0a5b22ab65f36f306209a2ac6b6ecb6e906dba1f4'

async function retailParameters() {
    const response = await fetch(tableUrl, {
        credentials:'omit', referrerPolicy:'no-referrer', redirect:'error',
        signal:AbortSignal.timeout(15000)
    })
    check(response.ok)
    // Cap the download before buffering it: the pinned hash verifies
    // content, not size.
    const declared = Number(response.headers.get('content-length'))
    check(!declared || declared <= 8*1024*1024)
    const data = await response.arrayBuffer()
    check(data.byteLength <= 8*1024*1024)
    check(await sha256(data) === tableHash)
    const match = /0x0001,\s*KEY_APP,\s*"([0-9a-f]{64})",\s*"([0-9a-f]{32})"/i.exec(new TextDecoder().decode(data))
    check(match)
    return match.slice(1).map(hex => Uint8Array.from(hex.match(/../g), pair => parseInt(pair,16)))
}

async function parameters(source, type, rev, input) {
    if (!source && type === 4 && rev === 1 && await sha256(input) === retailHash) {
        try {
            return await retailParameters()
        } catch {
            const error = Error('Automatic setup could not load or verify the public RPCS3 table. Check your connection and retry, or use the offline options.')
            error.name = 'EncryptedSelf'
            throw error
        }
    }
    // Parse only literal arrays in the installer's local vault. Never execute C#.
    const pattern = /selfType\s*==\s*(0x[\da-f]+|\d+)\s*&&\s*keyRev\s*==\s*(0x[\da-f]+|\d+)\s*\)\s*\{\s*erk\s*=\s*new\s+byte\[\]\s*\{([^}]*)\};\s*riv\s*=\s*new\s+byte\[\]\s*\{([^}]*)\}/gi
    const entry = [...source.matchAll(pattern)].find(m => Number(m[1]) === type && Number(m[2]) === rev)
    if (!entry) {
        const error = Error(source ? 'The selected vault does not match this SELF (type ' + type +
            ', revision 0x' + rev.toString(16) + ').' : 'Use BakuganSetup.exe above to decrypt EBOOT.BIN, or add your existing EBOOT.elf.')
        error.name = 'EncryptedSelf'
        throw error
    }
    const array = s => Uint8Array.from(s.match(/0x[\da-f]{2}/gi) || [], Number)
    return [array(entry[3]),array(entry[4])]
}

async function metadata(bytes, source, type, rev, input) {
    const [raw,iv] = await parameters(source,type,rev,input)
    check(raw.length === 32 && iv.length === 16 && bytes.length >= 96)
    const key = await crypto.subtle.importKey('raw',raw,'AES-CBC',false,['encrypt','decrypt'])
    // Web Crypto strips PKCS#7. Append the encrypted padding block for unpadded CBC.
    const pad = await crypto.subtle.encrypt({name:'AES-CBC',iv:bytes.slice(48,64)}, key, new Uint8Array())
    const block = bytes.slice(0,80)
    block.set(new Uint8Array(pad),64)
    const info = new Uint8Array(await crypto.subtle.decrypt({name:'AES-CBC',iv},key,block))
    if (info.slice(16,32).some(Boolean) || info.slice(48).some(Boolean)) throw Error('Wrong SELF key or damaged header.')
    return ctr(bytes.subarray(64),info.slice(0,16),info.slice(32,48))
}

export async function extract(file, vault = '') {
    check(file && file.size <= 32*1024*1024 && file.size >= 112)
    const bytes = new Uint8Array(await file.arrayBuffer())
    if (await matches(bytes)) return new Blob([bytes])
    const v = view(bytes)
    check(v.getUint32(0) === 0x53434500 && v.getUint16(10) === 1)
    const elf = offset(v,48), ph = offset(v,56), sh = offset(v,64), si = offset(v,72)
    check(elf + 64 <= bytes.length && ph <= bytes.length &&
          sh <= bytes.length && si <= bytes.length)
    check(v.getUint32(elf) === 0x7f454c46 && offset(v,24) <= size)
    const step = v.getUint16(elf+54), count = v.getUint16(elf+56)
    const sections = v.getUint16(elf+58)*v.getUint16(elf+60)
    check(step >= 56 && count > 0 && count < 128 && ph+step*count <= bytes.length)
    const out = new Uint8Array(size)
    function headers() {
        out.fill(0)
        check(offset(v,elf+32) + step*count <= size)
        out.set(bytes.subarray(elf,elf+64))
        out.set(bytes.subarray(ph,ph+step*count),offset(v,elf+32))
        if (sections && sh+sections <= bytes.length &&
            offset(v,elf+40) + sections <= size)
            out.set(bytes.subarray(sh,sh+sections),offset(v,elf+40))
    }
    async function copy(i,start,len,compressed,keys) {
        check(i < count && start+len <= bytes.length)
        const pos = offset(v,ph+i*step+8), n = offset(v,ph+i*step+32)
        if (!n || !len) return
        check(pos+n <= size)
        let data = bytes.subarray(start,start+len)
        if (keys) data = await ctr(data,...keys)
        if (compressed === 2) {
            const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream('deflate'))
            let written = 0
            for await (const chunk of stream) {
                check(written+chunk.length <= n)
                out.set(chunk,pos+written)
                written += chunk.length
            }
            check(written === n)
        } else {
            check(data.length >= n)
            out.set(data.subarray(0,n),pos)
        }
    }
    // A verified digest is stronger than the installer's plaintext entropy heuristic.
    const rev = v.getUint16(8)
    try {
        headers()
        check(si + count*32 <= bytes.length)
        for (let i=0; i<count; i++) {
            const p = si+i*32
            if (offset(v,p)) await copy(i,offset(v,p),offset(v,p+8),v.getUint32(p+16))
        }
        if (await matches(out)) return new Blob([out])
    } catch (error) {
        if (rev === 0x8000) throw error
    }
    check(rev !== 0x8000 && offset(v,16) <= bytes.length)
    headers()
    const body = await metadata(bytes.subarray(v.getUint32(12)+32,offset(v,16)),vault,
        v.getUint32(offset(v,40)+12),rev,bytes)
    const m = view(body), total = m.getUint32(12), keys = m.getUint32(16), base = 32+48*total
    check(total <= 256 && base+keys*16 <= body.length)
    function key(i) {
        check(i < keys)
        return body.slice(base+i*16,base+i*16+16)
    }
    for (let p=32; p<base; p+=48) {
        if (m.getUint32(p+16) !== 2) continue
        const pair = m.getUint32(p+32) === 3 ? [key(m.getUint32(p+36)),key(m.getUint32(p+40))] : null
        await copy(m.getUint32(p+20),offset(m,p),offset(m,p+8),m.getUint32(p+44),pair)
    }
    check(await matches(out))
    return new Blob([out])
}

// PS3Native CLI: node self.mjs <EBOOT.BIN> <EBOOT.elf>
import { readFile, rename, stat, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
const [, , input, output, ...extra] = process.argv
if (!input || !output || extra.length) { console.error('usage: node self.mjs <EBOOT.BIN> <EBOOT.elf>'); process.exit(2) }
if (resolve(input) === resolve(output)) {
    console.error('refusing to overwrite the input EBOOT.BIN')
    process.exit(2)
}
const info = await stat(input)
if (info.size > 32*1024*1024) { console.error(invalid); process.exit(1) }
const bytes = await readFile(input)
const blob = await extract(new Blob([bytes]))
// Atomic: a crash mid-write must not leave a truncated EBOOT.elf
// that later stages mistake for the decrypted executable.
const tmp = output + '.part'
await writeFile(tmp, Buffer.from(await blob.arrayBuffer()))
await rename(tmp, output)
console.log(`decrypted ${input} -> ${output}`)
