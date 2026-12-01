import AppKit
import Foundation

struct Skin: Decodable {
    struct Clip: Decodable {
        let fps: UInt8
        let frames: [String]
    }
    let id: String
    let clips: [String: Clip]
}

let package = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let skin = try JSONDecoder().decode(Skin.self, from: Data(contentsOf: package.appendingPathComponent("manifest.json")))
guard skin.id == "example.cream-square", let idle = skin.clips["idle"], !idle.frames.isEmpty else {
    throw CocoaError(.fileReadCorruptFile)
}

let side = 20
// Version, width, height, source frames per second, followed by packed RGBA.
var output = Data([1, UInt8(side), UInt8(side), idle.fps])
for frame in idle.frames {
    let png = try Data(contentsOf: package.appendingPathComponent(frame))
    guard let image = NSBitmapImageRep(data: png) else { throw CocoaError(.fileReadCorruptFile) }
    for y in 0..<side {
        for x in 0..<side {
            let sx = (2 * x + 1) * image.pixelsWide / (2 * side)
            let sy = (2 * y + 1) * image.pixelsHigh / (2 * side)
            guard let color = image.colorAt(x: sx, y: sy)?.usingColorSpace(.sRGB) else {
                throw CocoaError(.fileReadCorruptFile)
            }
            let rgba = [color.redComponent, color.greenComponent, color.blueComponent, color.alphaComponent]
            output.append(contentsOf: rgba.map { UInt8((min(1, max(0, $0)) * 255).rounded()) })
        }
    }
}
try FileHandle.standardOutput.write(contentsOf: output)
