// Cut the car out of its studio photo using macOS's built-in Vision subject lifting
// (no third-party model or download). Requires macOS 14+.
//
// Usage: swift scripts/hero/cutout_car.swift "<photo.jpg>" <out.png>
import Foundation
import Vision
import CoreImage
import ImageIO
import UniformTypeIdentifiers

let args = CommandLine.arguments
guard args.count == 3 else {
    FileHandle.standardError.write("usage: cutout_car.swift <photo> <out.png>\n".data(using: .utf8)!)
    exit(64)
}
let inURL = URL(fileURLWithPath: args[1])
let outURL = URL(fileURLWithPath: args[2])

guard let source = CGImageSourceCreateWithURL(inURL as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
    FileHandle.standardError.write("cannot read \(inURL.path)\n".data(using: .utf8)!)
    exit(66)
}

let request = VNGenerateForegroundInstanceMaskRequest()
let handler = VNImageRequestHandler(cgImage: image, options: [:])
try handler.perform([request])
guard let observation = request.results?.first else {
    FileHandle.standardError.write("no subject found\n".data(using: .utf8)!)
    exit(65)
}

// Full-frame output (not cropped) so the cut-out stays registered with the photo.
let buffer = try observation.generateMaskedImage(
    ofInstances: observation.allInstances, from: handler, croppedToInstancesExtent: false)
let masked = CIImage(cvPixelBuffer: buffer)
guard let rendered = CIContext().createCGImage(masked, from: masked.extent),
      let dest = CGImageDestinationCreateWithURL(outURL as CFURL, UTType.png.identifier as CFString, 1, nil) else {
    exit(70)
}
CGImageDestinationAddImage(dest, rendered, nil)
guard CGImageDestinationFinalize(dest) else { exit(74) }
print("wrote \(outURL.path) (\(rendered.width)x\(rendered.height))")
