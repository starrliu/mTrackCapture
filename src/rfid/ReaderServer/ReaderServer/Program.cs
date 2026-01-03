using System.Globalization;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using Impinj.OctaneSdk;

namespace ReaderServer;

public class Program
{
    public static async Task<int> Main(string[] args)
    {
        if (!ServerOptions.TryParse(args, out var options, out var error))
        {
            Console.Error.WriteLine($"[RFID] {error}");
            ServerOptions.PrintUsage();
            return 1;
        }

        try
        {
            var config = ReaderConfiguration.Load(options!.ConfigPath);
            var app = new ReaderServerApp(config, options!);
            await app.RunAsync();
            return 0;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[RFID] Fatal error: {ex.Message}");
            Console.Error.WriteLine(ex);
            return 1;
        }
    }
}

internal sealed class ReaderServerApp : IDisposable
{
    private static readonly bool _enableDebug = false; // Set to true to enable debug output
    
    private readonly ReaderConfiguration _config;
    private readonly ServerOptions _options;
    private readonly ImpinjReader _reader = new();
    private TcpListener? _listener;
    private NetworkStream? _stream;
    private StreamWriter? _writer;
    private bool _isReading;
    private readonly object _writerLock = new();

    public ReaderServerApp(ReaderConfiguration config, ServerOptions options)
    {
        _config = config;
        _options = options;
    }

    public async Task RunAsync()
    {
        Console.WriteLine("[RFID] Initializing reader...");
        InitializeReader();
        Console.WriteLine("[RFID] Reader initialized. Listening for controller connection...");

        _listener = new TcpListener(IPAddress.Any, _options.Port);
        _listener.Start();

        using var client = await _listener.AcceptTcpClientAsync();
        Console.WriteLine("[RFID] Controller connected.");
        using var stream = client.GetStream();
        _stream = stream;
        _writer = new StreamWriter(stream, Encoding.UTF8) { AutoFlush = true };
        var reader = new StreamReader(stream, Encoding.UTF8);

        SendStatus("#READY");

        string? line;
        try
        {
            while ((line = await reader.ReadLineAsync()) != null)
            {
                await HandleCommandAsync(line.Trim());
            }
        }
        catch (IOException ioEx)
        {
            Console.Error.WriteLine($"[RFID] Connection closed: {ioEx.Message}");
        }
        finally
        {
            await StopReadingAsync();
            Console.WriteLine("[RFID] Controller disconnected.");
        }
    }

    private void InitializeReader()
    {
        _reader.TagsReported += OnTagsReported;
        _reader.Connect(_config.HostName);
        var settings = _reader.QueryDefaultSettings();

        settings.Antennas.DisableAll();
        foreach (var port in _config.AntennaPorts)
        {
            var antenna = settings.Antennas.GetAntenna(port);
            antenna.IsEnabled = true;
            antenna.MaxTxPower = true;
            antenna.MaxRxSensitivity = true;
        }

        settings.RfMode = _config.RfMode;
        settings.SearchMode = (SearchMode)_config.SearchMode;
        settings.Session = _config.Session;
        settings.TagPopulationEstimate = _options.TagPopulation;

        settings.Report.Mode = ReportMode.Individual;
        settings.Report.IncludeFirstSeenTime = true;
        settings.Report.IncludeLastSeenTime = true;
        settings.Report.IncludeAntennaPortNumber = true;
        settings.Report.IncludePeakRssi = true;
        settings.Report.IncludeChannel = true;
        settings.Report.IncludeDopplerFrequency = true;
        settings.Report.IncludePhaseAngle = true;
        settings.Report.IncludeSeenCount = true;

        settings.Filters.Mode = TagFilterMode.UseTagSelectFilters;
        settings.Filters.TagSelectFilters.Clear();

        if (!string.IsNullOrWhiteSpace(_config.EpcPrefix))
        {
            settings.Filters.TagSelectFilters.Add(TagSelectFilterFactory.CreatePrefixFilter(_config.EpcPrefix));
        }

        if (!string.IsNullOrWhiteSpace(_config.EpcSuffix))
        {
            settings.Filters.TagSelectFilters.Add(TagSelectFilterFactory.CreateSuffixFilter(_config.EpcSuffix, _config.EpcLength));
        }

        _reader.ApplySettings(settings);
    }

    private async Task HandleCommandAsync(string command)
    {
        if (string.IsNullOrWhiteSpace(command))
        {
            return;
        }

        switch (command.ToUpperInvariant())
        {
            case "START":
                await StartReadingAsync();
                break;
            case "STOP":
                await StopReadingAsync();
                SendStatus("#STOPPED");
                break;
            case "PING":
                SendStatus("#PONG");
                break;
            default:
                SendStatus("#ERROR Unknown command");
                break;
        }
    }

    private Task StartReadingAsync()
    {
        if (_isReading)
        {
            if (_enableDebug) Console.WriteLine("[RFID] DEBUG: StartReadingAsync called but already reading");
            SendStatus("#WARN Already running");
            return Task.CompletedTask;
        }

        if (_enableDebug) Console.WriteLine("[RFID] DEBUG: Starting reader...");
        _reader.Start();
        _isReading = true;
        if (_enableDebug) Console.WriteLine("[RFID] DEBUG: Reader started, waiting for tags...");
        SendStatus("#STARTED");
        return Task.CompletedTask;
    }

    private Task StopReadingAsync()
    {
        if (!_isReading)
        {
            return Task.CompletedTask;
        }

        try
        {
            _reader.Stop();
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[RFID] Failed to stop reader: {ex.Message}");
        }

        _isReading = false;
        return Task.CompletedTask;
    }

    private void OnTagsReported(ImpinjReader sender, TagReport report)
    {
        if (_enableDebug) Console.WriteLine($"[RFID] OnTagsReported: {report.Tags.Count} tags");
        foreach (Tag tag in report.Tags)
        {
            var payload = string.Join(',',
                tag.LastSeenTime.LocalDateTime.ToString("yyyy-MM-dd HH:mm:ss.fff", CultureInfo.InvariantCulture),
                tag.Epc.ToHexString(),
                tag.PeakRssiInDbm.ToString(CultureInfo.InvariantCulture),
                tag.PhaseAngleInRadians.ToString(CultureInfo.InvariantCulture),
                tag.TagSeenCount.ToString(CultureInfo.InvariantCulture),
                tag.AntennaPortNumber.ToString(CultureInfo.InvariantCulture),
                tag.ChannelInMhz.ToString(CultureInfo.InvariantCulture),
                tag.RfDopplerFrequency.ToString(CultureInfo.InvariantCulture));

            if (_enableDebug) Console.WriteLine($"[RFID] DEBUG: Writing data line: {payload.Substring(0, Math.Min(50, payload.Length))}...");
            WriteDataLine(payload);
        }
    }

    private void WriteDataLine(string line)
    {
        lock (_writerLock)
        {
            if (_writer == null)
            {
                if (_enableDebug) Console.Error.WriteLine("[RFID] DEBUG: WriteDataLine called but _writer is null!");
                return;
            }
            _writer.WriteLine(line);
            if (_enableDebug) Console.WriteLine($"[RFID] DEBUG: WriteDataLine sent to stream (length: {line.Length})");
        }
    }

    private void SendStatus(string status)
    {
        lock (_writerLock)
        {
            _writer?.WriteLine(status);
        }
    }

    public void Dispose()
    {
        _writer?.Dispose();
        _stream?.Dispose();
        _listener?.Stop();

        if (_reader.IsConnected)
        {
            try
            {
                _reader.Disconnect();
            }
            catch
            {
                // ignored
            }
        }
    }
}

internal sealed class ReaderConfiguration
{
    public string HostName { get; set; } = string.Empty;
    public List<ushort> AntennaPorts { get; set; } = new();
    public uint RfMode { get; set; }
    public ushort SearchMode { get; set; }
    public ushort Session { get; set; }
    public ushort EpcLength { get; set; }
    public string EpcPrefix { get; set; } = string.Empty;
    public string EpcSuffix { get; set; } = string.Empty;

    public static ReaderConfiguration Load(string path)
    {
        if (!File.Exists(path))
        {
            throw new FileNotFoundException("Reader config file not found.", path);
        }

        var json = File.ReadAllText(path);
        var config = JsonSerializer.Deserialize<ReaderConfiguration>(json, new JsonSerializerOptions
        {
            PropertyNameCaseInsensitive = true
        });

        if (config == null)
        {
            throw new InvalidOperationException("Failed to deserialize reader configuration.");
        }

        if (string.IsNullOrWhiteSpace(config.HostName))
        {
            throw new InvalidOperationException("Reader configuration requires hostName.");
        }

        if (config.AntennaPorts.Count == 0)
        {
            throw new InvalidOperationException("Reader configuration requires at least one antenna port.");
        }

        return config;
    }
}

internal sealed class ServerOptions
{
    public string ConfigPath { get; }
    public int Port { get; }
    public ushort TagPopulation { get; }

    private ServerOptions(string configPath, int port, ushort tagPopulation)
    {
        ConfigPath = configPath;
        Port = port;
        TagPopulation = tagPopulation;
    }

    public static bool TryParse(string[] args, out ServerOptions? options, out string error)
    {
        string? configPath = null;
        int port = 9100;
        ushort? tagPopulation = null;
        error = string.Empty;

        for (int i = 0; i < args.Length; i++)
        {
            switch (args[i])
            {
                case "--config":
                    if (i + 1 >= args.Length)
                    {
                        error = "Missing value for --config.";
                        options = null;
                        return false;
                    }
                    configPath = args[++i];
                    break;
                case "--port":
                    if (i + 1 >= args.Length || !int.TryParse(args[++i], out port))
                    {
                        error = "Invalid value for --port.";
                        options = null;
                        return false;
                    }
                    break;
                case "--tag-population":
                    if (i + 1 >= args.Length || !ushort.TryParse(args[++i], out var parsed))
                    {
                        error = "Invalid value for --tag-population.";
                        options = null;
                        return false;
                    }
                    tagPopulation = parsed;
                    break;
                default:
                    error = $"Unknown argument '{args[i]}'.";
                    options = null;
                    return false;
            }
        }

        if (configPath == null)
        {
            error = "Missing --config argument.";
            options = null;
            return false;
        }

        if (tagPopulation == null)
        {
            error = "Missing --tag-population argument.";
            options = null;
            return false;
        }

        options = new ServerOptions(configPath, port, tagPopulation.Value);
        return true;
    }

    public static void PrintUsage()
    {
        Console.WriteLine("Usage: ReaderServer --config <path> --tag-population <ushort> [--port <int>]");
    }
}

internal static class TagSelectFilterFactory
{
    public static TagSelectFilter CreatePrefixFilter(string prefix) =>
        new()
        {
            TagMask = prefix,
            BitPointer = 32,
            BitCount = (ushort)(prefix.Length * 4),
            MemoryBank = MemoryBank.Epc,
            MatchAction = StateUnawareAction.Select,
            NonMatchAction = StateUnawareAction.Unselect
        };

    public static TagSelectFilter CreateSuffixFilter(string suffix, ushort epcLength) =>
        new()
        {
            TagMask = suffix,
            BitPointer = (ushort)(32 + epcLength - suffix.Length * 4),
            BitCount = (ushort)(suffix.Length * 4),
            MemoryBank = MemoryBank.Epc,
            MatchAction = StateUnawareAction.Select,
            NonMatchAction = StateUnawareAction.Unselect
        };
}
