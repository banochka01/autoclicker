import SwiftUI

/// A tap target stored as fractions of the web area, so it survives rotation.
struct TapPoint: Identifiable, Codable, Equatable {
    var id = UUID()
    var fx: Double
    var fy: Double
}

struct ContentView: View {
    @StateObject private var web = WebModel()
    @AppStorage("url") private var urlText = "https://www.google.com"
    @AppStorage("interval") private var intervalMs: Double = 100
    @AppStorage("points") private var pointsData = Data()

    @State private var points: [TapPoint] = []
    @State private var editing = false
    @State private var running = false
    @State private var clicks = 0
    @State private var timer: Timer?

    var body: some View {
        VStack(spacing: 0) {
            addressBar
            Divider()
            GeometryReader { geo in
                ZStack {
                    WebViewContainer(webView: web.webView)

                    if editing {
                        Color.black.opacity(0.15)
                            .contentShape(Rectangle())
                            .gesture(DragGesture(minimumDistance: 0).onEnded { v in
                                points.append(TapPoint(fx: clamp(v.location.x / geo.size.width),
                                                       fy: clamp(v.location.y / geo.size.height)))
                                save()
                            })
                    }

                    ForEach(Array(points.enumerated()), id: \.element.id) { index, p in
                        MarkerView(number: index + 1, running: running, editing: editing)
                            .position(x: p.fx * geo.size.width, y: p.fy * geo.size.height)
                            .gesture(DragGesture().onChanged { v in
                                guard let i = points.firstIndex(where: { $0.id == p.id }) else { return }
                                points[i].fx = clamp(v.location.x / geo.size.width)
                                points[i].fy = clamp(v.location.y / geo.size.height)
                            }.onEnded { _ in save() })
                            .simultaneousGesture(TapGesture(count: 2).onEnded {
                                points.removeAll { $0.id == p.id }
                                save()
                            })
                            .allowsHitTesting(editing)
                    }

                    if editing {
                        VStack {
                            Text("Тап — добавить точку · перетащить — сдвинуть · двойной тап — удалить")
                                .font(.caption)
                                .padding(8)
                                .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 8))
                                .padding(8)
                                .allowsHitTesting(false)
                            Spacer()
                        }
                    }
                }
            }
            controls
        }
        .onAppear {
            points = (try? JSONDecoder().decode([TapPoint].self, from: pointsData)) ?? []
            web.load(urlText)
        }
        .onChange(of: intervalMs) { _ in
            if running { start() }
        }
        .onDisappear { stop() }
    }

    private var addressBar: some View {
        HStack(spacing: 8) {
            Button { web.webView.goBack() } label: { Image(systemName: "chevron.left") }
            TextField("Адрес или поиск", text: $urlText)
                .textFieldStyle(.roundedBorder)
                .keyboardType(.URL)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .submitLabel(.go)
                .onSubmit { web.load(urlText) }
            Button {
                if web.isLoading {
                    web.webView.stopLoading()
                } else {
                    web.webView.reload()
                }
            } label: {
                Image(systemName: web.isLoading ? "xmark" : "arrow.clockwise")
            }
        }
        .padding(8)
    }

    private var controls: some View {
        VStack(spacing: 10) {
            HStack {
                Text("Интервал")
                Slider(value: $intervalMs, in: 10...2000, step: 10)
                Text("\(Int(intervalMs)) мс")
                    .monospacedDigit()
                    .frame(width: 72, alignment: .trailing)
            }
            HStack {
                Button(editing ? "Готово" : "Точки") {
                    if !editing { stop() }
                    editing.toggle()
                }
                .buttonStyle(.bordered)

                Button("Очистить", role: .destructive) {
                    points.removeAll()
                    save()
                }
                .buttonStyle(.bordered)
                .disabled(points.isEmpty || running)

                Spacer()

                Text("Кликов: \(clicks)")
                    .font(.footnote)
                    .monospacedDigit()

                Button(running ? "Стоп" : "Старт") {
                    if running { stop() } else { start() }
                }
                .buttonStyle(.borderedProminent)
                .tint(running ? .red : .green)
                .disabled(points.isEmpty || editing)
            }
        }
        .padding()
        .background(.bar)
    }

    private func start() {
        timer?.invalidate()
        running = true
        UIApplication.shared.isIdleTimerDisabled = true
        let t = Timer(timeInterval: intervalMs / 1000, repeats: true) { _ in
            web.tap(points)
            clicks += points.count
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    private func stop() {
        timer?.invalidate()
        timer = nil
        running = false
        UIApplication.shared.isIdleTimerDisabled = false
    }

    private func save() {
        pointsData = (try? JSONEncoder().encode(points)) ?? Data()
    }

    private func clamp(_ v: Double) -> Double { min(max(v, 0), 1) }
}

struct MarkerView: View {
    let number: Int
    let running: Bool
    let editing: Bool

    var body: some View {
        ZStack {
            Circle()
                .fill((running ? Color.red : Color.blue).opacity(editing ? 0.55 : 0.35))
            Circle()
                .stroke(Color.white, lineWidth: 2)
            Text("\(number)")
                .font(.system(size: 13, weight: .bold))
                .foregroundColor(.white)
        }
        .frame(width: 36, height: 36)
        .contentShape(Circle())
    }
}
