using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Text;
using Tizen.Applications;
using Tizen.NUI;
using Tizen.NUI.BaseComponents;
using Tizen.TV.FLUX;
using Tizen.TV.FLUX.Component;
using Tizen.TV.Service.ViewPlugin.Page;

// Version 22 intentionally supersedes the stock ViewPluginPages version 21
// registration for TabMediaLayer while leaving every other page registration stock.
namespace Tizen.TV.Service.ViewPlugin.Page
{
    public sealed class Factory : IViewPluginFactory
    {
        public bool GetViewPlugin(ref ViewPluginPageVersionManager versions) =>
            versions.Add(Frame.PageSurface.OwnedTabMediaPage.ClassId,
                new ViewPluginAgent(new DelegateFork(Frame.PageSurface.OwnedTabMediaPage.Alloc), 22),
                "Source-owned TabMediaLayer shell; stock model/view implementation retained");
    }
}

namespace Frame.PageSurface
{
public sealed class OwnedTabMediaPage : ViewPluginPageBase
{
    public const string ClassId = "TabMediaLayer";
    private bool observing;

    public OwnedTabMediaPage(string instanceId) : base(ClassId, instanceId) { }

    public static ViewPluginPageBase Alloc(string instanceId) =>
        new OwnedTabMediaPage(instanceId);

    public override void Create(FluxView host, Tile root)
    {
        base.Create(host, root);
        CreateViewModel(root);
        CreateView(host);
    }

    public override void CreateViewModel(Tile root)
    {
        var model = NewPageModel.GetInstance();
        var vm = new MultiViewModel(model, usingTab: true);
        ViewModel = vm;
        vm.SetRoot(root);
        model.AddObserver(vm);
        observing = true;
    }

    public override void CreateView(FluxView host)
    {
        var view = new OwnedTabMediaView((MultiViewModel)ViewModel);
        view.CreateViews(host);
        MainView = view;
    }

    public override void Start()
    {
        SetObserving(true);
        base.Start();
    }

    public override void Stop(bool keepVm)
    {
        SetObserving(false);
        base.Stop(keepVm);
    }

    public override void Update(Tile tile)
    {
        base.Update(tile);
        if (MainView is MediaView media)
            media.UpdateBackGround();
    }

    public override void Destroy()
    {
        SetObserving(false);
        base.Destroy();
    }

    private void SetObserving(bool value)
    {
        if (ViewModel is not IModelObserver observer || observing == value)
            return;

        var model = NewPageModel.GetInstance();
        if (value) model.AddObserver(observer);
        else model.RemoveObserver(observer);
        observing = value;
    }
}

public sealed class OwnedTabMediaView : TabMediaView
{
    private readonly MultiViewModel nativeVm;
    private FrameRendererSurface surface;
    private readonly OwnedWindowInput ownedInput = new OwnedWindowInput();
    private View stockScrollView;
    private Tizen.NUI.Timer focusRetryTimer;
    private bool stockScrollSuppressed;

    public OwnedTabMediaView(MultiViewModel vm) : base(vm)
    {
        nativeVm = vm;
        vm.AddObserver(this);
        vm.TabDataReset += OnTabDataReset;
    }

    public override void CreateViews(object parent)
    {
        base.CreateViews(parent);
        try
        {
            surface = FrameRendererSurface.Attach(ResolveProofHost(), nativeVm);
            if (surface != null)
            {
                surface.LiveTvRequested += LaunchLiveTv;
                surface.StockNavigationRequested += ExitToStockNavigation;
                surface.BackRequested += ExitToStockNavigation;
            }
        }
        catch
        {
            surface = null;
        }
    }

    public override void OnShow(bool withAnimation)
    {
        base.OnShow(withAnimation);
        if (surface != null)
        {
            if (!ownedInput.ActivateAndGrab()) return;
            surface.RefreshNativeContent(nativeVm);
            if (surface.Show())
            {
                SuppressStockScroll();
                StartFocusRetry();
            }
            else
            {
                surface.Hide();
                ownedInput.Release();
                RestoreStockScroll();
            }
        }
    }

    public override void OnHide()
    {
        CancelFocusRetry();
        ownedInput.Release();
        RestoreStockScroll();
        surface?.Hide();
        base.OnHide();
    }

    public override void OnDestroy()
    {
        CancelFocusRetry();
        ownedInput.Dispose();
        nativeVm.TabDataReset -= OnTabDataReset;
        nativeVm.RemoveObserver(this);
        if (surface != null)
        {
            surface.LiveTvRequested -= LaunchLiveTv;
            surface.StockNavigationRequested -= ExitToStockNavigation;
            surface.BackRequested -= ExitToStockNavigation;
        }
        RestoreStockScroll();
        surface?.Dispose();
        surface = null;
        stockScrollView = null;
        base.OnDestroy();
    }

    public override void OnNotify(PageViewModelEventArgs args)
    {
        base.OnNotify(args);
        surface?.RefreshNativeContent(nativeVm);
    }

    private void OnTabDataReset()
    {
        surface?.RefreshNativeContent(nativeVm);
    }

    private static void LaunchLiveTv()
    {
        try
        {
            var control = new AppControl
            {
                ApplicationId = "org.tizen.tv-viewer"
            };
            AppControl.SendLaunchRequest(control, null);
        }
        catch
        {
            // The stock launch path can be rejected during a source transition.
            // Selection remains owned and no alternate or synthetic action runs.
        }
    }

    private void ExitToStockNavigation()
    {
        CancelFocusRetry();
        ownedInput.Release();
        RestoreStockScroll();
        surface?.Hide();
    }

    public FrameRendererSurface InteractiveSurface => surface;

    public void ApplyTheme(ScaffoldTheme theme)
    {
        surface?.ApplyTheme(theme);
    }

    private void StartFocusRetry()
    {
        CancelFocusRetry();
        try
        {
            focusRetryTimer = new Tizen.NUI.Timer(250u);
            focusRetryTimer.Tick += OnFocusRetryTimerTick;
            focusRetryTimer.Start();
        }
        catch
        {
            CancelFocusRetry();
        }
    }

    private bool OnFocusRetryTimerTick(object sender, Tizen.NUI.Timer.TickEventArgs args)
    {
        FrameRendererSurface currentSurface = surface;
        if (currentSurface != null && !currentSurface.OwnsCurrentFocus)
            currentSurface.TakeFocus();
        CancelFocusRetry();
        return false;
    }

    private void CancelFocusRetry()
    {
        Tizen.NUI.Timer timer = focusRetryTimer;
        if (timer == null) return;
        focusRetryTimer = null;
        try { timer.Stop(); } catch { }
        try { timer.Tick -= OnFocusRetryTimerTick; } catch { }
        try { ((BaseHandle)timer).Dispose(); } catch { }
    }

    private void SuppressStockScroll()
    {
        View stock = ResolveStockScrollView();
        if (stock == null || stockScrollSuppressed) return;
        stock.Hide();
        stockScrollSuppressed = true;
    }

    private void RestoreStockScroll()
    {
        if (stockScrollView == null || !stockScrollSuppressed) return;
        stockScrollView.Show();
        stockScrollSuppressed = false;
    }

    private View ResolveStockScrollView()
    {
        if (stockScrollView != null) return stockScrollView;
        try
        {
            FieldInfo field = typeof(MediaView).GetField(
                "scrollView", BindingFlags.Instance | BindingFlags.NonPublic);
            stockScrollView = field?.GetValue(this) as View;
        }
        catch
        {
            stockScrollView = null;
        }
        return stockScrollView;
    }

    private Layout ResolveProofHost()
    {
        try
        {
            object background = backgroundView;
            if (background != null)
            {
                MethodInfo getBgFrame = background.GetType().GetMethod(
                    "GetBGFrame",
                    BindingFlags.Instance | BindingFlags.NonPublic,
                    binder: null,
                    types: Type.EmptyTypes,
                    modifiers: null);

                if (getBgFrame != null &&
                    !getBgFrame.IsStatic &&
                    getBgFrame.ReturnType == typeof(Layout) &&
                    getBgFrame.Invoke(background, null) is Layout bgFrame)
                {
                    return bgFrame;
                }
            }
        }
        catch
        {
            // The proof must fail closed and leave the stock view intact.
        }

        return rootLayout;
    }
}

public enum ScaffoldTheme
{
    Gallery,
    Cinema
}

// Source-owned 1920x1080 interactive layout. Stock CompCSFS actions are
// retained as renderer-free IPC bindings; every visible card is NUI-owned.
public sealed class FrameRendererSurface : IDisposable
{
    private sealed class FocusItem
    {
        internal readonly View View;
        internal readonly string Id;
        internal readonly float X;
        internal readonly float Y;
        internal readonly float Width;
        internal readonly float Height;
        internal readonly bool IsApp;
        internal readonly bool IsContinueWatching;
        internal readonly bool IsLiveTv;
        internal readonly int Ordinal;
        internal bool Available;

        internal FocusItem(View view, string id, float x, float y, float width, float height,
            bool isApp, bool isContinueWatching, bool isLiveTv, int ordinal)
        {
            View = view;
            Id = id;
            X = x;
            Y = y;
            Width = width;
            Height = height;
            IsApp = isApp;
            IsContinueWatching = isContinueWatching;
            IsLiveTv = isLiveTv;
            Ordinal = ordinal;
            Available = isLiveTv || (!isApp && !isContinueWatching);
        }
    }

    private sealed class ContinueWatchingCard
    {
        internal readonly Layout Root;
        private readonly ImageView artwork;
        private readonly TextBox title;
        private readonly TextBox provider;
        private readonly View progressFill;
        private readonly float width;

        internal ContinueWatchingCard(string name, float x, float y,
            float width, float height, float cornerRadius, bool cinemaStyle)
        {
            this.width = width;
            Root = NewLayout(name, x, y, width, height);
            ((View)Root).ClippingMode = ClippingModeType.ClipToBoundingBox;
            ((View)Root).CornerRadius = new Vector4(
                cornerRadius, cornerRadius, cornerRadius, cornerRadius);
            ((View)Root).CornerRadiusPolicy = VisualTransformPolicyType.Absolute;
            ((View)Root).Focusable = true;

            Add(Root, Plate(name + ".Background", 0f, 0f, width, height,
                cinemaStyle ? 0.063f : 0.027f,
                cinemaStyle ? 0.090f : 0.075f,
                cinemaStyle ? 0.102f : 0.094f, 1f, false));
            artwork = DynamicImage(name + ".Artwork", 0f, 0f, width, height);
            artwork.FittingMode = FittingModeType.ScaleToFill;
            Add(Root, artwork);

            float metadataHeight = cinemaStyle ? 66f : 62f;
            Add(Root, Plate(name + ".MetadataScrim", 0f,
                height - metadataHeight, width, metadataHeight,
                0.015f, 0.022f, 0.027f, cinemaStyle ? 0.88f : 0.82f, false));
            title = CinemaLabel(String.Empty, 12f, height - metadataHeight + 3f,
                width - 24f, 30f, cinemaStyle ? 18 : 17, Ivory);
            provider = CinemaLabel(String.Empty, 12f,
                height - metadataHeight + 31f, width - 24f, 24f,
                cinemaStyle ? 14 : 13, SecondaryIvory);
            Add(Root, title);
            Add(Root, provider);

            Add(Root, Plate(name + ".ProgressTrack", 0f, height - 4f,
                width, 4f, 0.72f, 0.69f, 0.66f, 0.34f, false));
            progressFill = Plate(name + ".ProgressFill", 0f, height - 4f,
                0f, 4f, 0.78f, 0.545f, 0.337f, 1f, false);
            Add(Root, progressFill);
            ((View)Root).Hide();
        }

        internal void Update(ContinueWatchingPresentation presentation,
            bool available)
        {
            if (!available || presentation == null)
            {
                artwork.ResourceUrl = String.Empty;
                artwork.Hide();
                title.Text = String.Empty;
                provider.Text = String.Empty;
                progressFill.SizeWidth = 0f;
                ((View)Root).Hide();
                return;
            }

            string displayTitle = presentation.DisplayTitle;
            if (String.IsNullOrWhiteSpace(displayTitle))
                displayTitle = presentation.ProgramTitle;
            title.Text = String.IsNullOrWhiteSpace(displayTitle)
                ? "Continue Watching"
                : displayTitle;
            provider.Text = String.IsNullOrWhiteSpace(presentation.AppName)
                ? "Continue Watching"
                : presentation.AppName;
            progressFill.SizeWidth = width * presentation.ProgressFraction;

            if (String.IsNullOrWhiteSpace(presentation.ArtworkPath))
            {
                artwork.ResourceUrl = String.Empty;
                artwork.Hide();
            }
            else
            {
                artwork.ResourceUrl = presentation.ArtworkPath;
                artwork.Show();
            }
            ((View)Root).Show();
        }
    }

    private sealed class AppCard
    {
        internal readonly Layout Root;
        private readonly ImageView artwork;

        internal AppCard(string name, float x, float y,
            float width, float height, float cornerRadius)
        {
            Root = NewLayout(name, x, y, width, height);
            ((View)Root).ClippingMode = ClippingModeType.ClipToBoundingBox;
            ((View)Root).CornerRadius = new Vector4(
                cornerRadius, cornerRadius, cornerRadius, cornerRadius);
            ((View)Root).CornerRadiusPolicy = VisualTransformPolicyType.Absolute;
            ((View)Root).Focusable = true;
            Add(Root, Plate(name + ".Background", 0f, 0f, width, height,
                0.063f, 0.090f, 0.102f, 1f, false));
            artwork = DynamicImage(name + ".Artwork", 0f, 0f, width, height);
            artwork.FittingMode = FittingModeType.ScaleToFill;
            Add(Root, artwork);
            ((View)Root).Hide();
        }

        internal void Update(
            NativeAppPresentation presentation,
            bool available,
            string fallbackArtworkPath = null)
        {
            if (!available)
            {
                artwork.ResourceUrl = String.Empty;
                artwork.Hide();
                ((View)Root).Hide();
                return;
            }

            string path = presentation?.ArtworkPath;
            if (String.IsNullOrWhiteSpace(path)) path = fallbackArtworkPath;
            if (String.IsNullOrWhiteSpace(path))
            {
                artwork.ResourceUrl = String.Empty;
                artwork.Hide();
            }
            else
            {
                artwork.ResourceUrl = path;
                artwork.Show();
            }
            ((View)Root).Show();
        }
    }

    public const ScaffoldTheme DefaultTheme = ScaffoldTheme.Gallery;
    public const string GalleryArtworkPath =
        "/opt/usr/home/owner/apps_rw/com.samsung.tv.csfs/data/gallery-artwork.jpg";
    public const string LiveTvArtworkPath =
        "/opt/usr/home/owner/apps_rw/com.samsung.tv.csfs/data/live-tv.png";
    public const string ThemeSettingPath =
        "/opt/usr/home/owner/apps_rw/com.samsung.tv.csfs/data/frame-home-theme";
    public const string ThemeControlId = "Theme";
    private static readonly Color Ivory =
        new Color(0.965f, 0.918f, 0.859f, 1f);
    private static readonly Color SecondaryIvory =
        new Color(0.847f, 0.812f, 0.765f, 1f);
    private static readonly Color Bronze =
        new Color(0.780f, 0.545f, 0.337f, 1f);

    public event Action<string> Selected;
    public event Action LiveTvRequested;
    public event Action StockNavigationRequested;
    public event Action BackRequested;

    public bool LastSetFocusResult { get; private set; }
    public string FocusDebugState { get; private set; } = "not-attempted";
    public string CurrentOwnedFocusId => GetFocusedOwnedItemId();
    public bool OwnsCurrentFocus => CurrentOwnedFocusId != null;
    public bool NativeLiveTvSelectionBound { get; private set; }

    private Layout root;
    private Layout gallery;
    private Layout cinema;
    private Layout galleryAppsRail;
    private Layout galleryContinueRail;
    private Layout cinemaAppsRail;
    private Layout cinemaContinueRail;
    private View focusOverlay;
    private View focusInnerOverlay;
    private View selectionOverlay;
    private ImageView cinemaHeroFallbackImage;
    private ImageView cinemaHeroImage;
    private TextBox cinemaHeroEyebrow;
    private TextBox cinemaHeroTitle;
    private TextBox cinemaHeroSubtitle;
    private TextBox cinemaHeroPlayMark;
    private TextBox cinemaHeroResume;
    private View cinemaHeroProgressFill;
    private readonly List<FocusItem> galleryItems = new List<FocusItem>();
    private readonly List<FocusItem> cinemaItems = new List<FocusItem>();
    private readonly List<FocusItem> galleryAppItems = new List<FocusItem>();
    private readonly List<AppCard> galleryAppCards = new List<AppCard>();
    private readonly List<TextBox> galleryAppLabels = new List<TextBox>();
    private readonly List<FocusItem> galleryContinueItems = new List<FocusItem>();
    private readonly List<ContinueWatchingCard> galleryContinueCards =
        new List<ContinueWatchingCard>();
    private readonly List<FocusItem> cinemaAppItems = new List<FocusItem>();
    private readonly List<AppCard> cinemaAppCards = new List<AppCard>();
    private readonly List<TextBox> cinemaAppLabels = new List<TextBox>();
    private readonly List<FocusItem> cinemaContinueItems = new List<FocusItem>();
    private readonly List<ContinueWatchingCard> cinemaContinueCards =
        new List<ContinueWatchingCard>();
    private readonly List<NativeActionBinding> nativeAppActionBindings =
        new List<NativeActionBinding>();
    private readonly List<NativeActionBinding> nativeContinueActionBindings =
        new List<NativeActionBinding>();
    private readonly NativeActionBinding liveTvActionBinding =
        new NativeActionBinding();
    private readonly List<FocusItem> activeItems = new List<FocusItem>();
    private readonly ContinueWatchingPresentation[] continuePresentations =
        new ContinueWatchingPresentation[5];
    private View previousFocus;
    private MultiViewModel latestVm;
    private ScaffoldTheme currentTheme;
    private int heroSourceOrdinal = -1;
    private bool shown;
    private bool disposed;

    private FrameRendererSurface(Layout host, MultiViewModel vm)
    {
        latestVm = vm;
        for (int i = 0; i < 5; i++)
        {
            nativeAppActionBindings.Add(new NativeActionBinding());
            nativeContinueActionBindings.Add(new NativeActionBinding());
        }
        root = NewLayout("Frame.PageSurface.Root", 0f, 0f, 1920f, 1080f);
        gallery = BuildGallery();
        cinema = BuildCinema();
        galleryContinueRail = BuildGalleryContinueWatchingRail();
        galleryAppsRail = BuildGalleryAppsRail();
        cinemaContinueRail = BuildCinemaContinueWatchingRail();
        cinemaAppsRail = BuildCinemaAppsRail();

        ((Container)root).Add((View)(object)gallery);
        ((Container)root).Add((View)(object)cinema);
        ((Container)root).Add((View)(object)galleryContinueRail);
        ((Container)root).Add((View)(object)galleryAppsRail);
        ((Container)root).Add((View)(object)cinemaContinueRail);
        ((Container)root).Add((View)(object)cinemaAppsRail);
        focusOverlay = FocusRing("Frame.PageSurface.FocusOverlay", 4f,
            new Color(0.965f, 0.918f, 0.859f, 1f));
        focusInnerOverlay = FocusRing("Frame.PageSurface.FocusInnerOverlay", 2f,
            new Color(0.031f, 0.043f, 0.051f, 1f));
        selectionOverlay = FocusRing("Frame.PageSurface.SelectionOverlay", 2f,
            new Color(0.780f, 0.545f, 0.337f, 1f));
        focusOverlay.Hide();
        focusInnerOverlay.Hide();
        selectionOverlay.Hide();
        ((Container)root).Add(selectionOverlay);
        ((Container)root).Add(focusOverlay);
        ((Container)root).Add(focusInnerOverlay);
        ((Container)host).Add((View)(object)root);
        SetTheme(ReadThemeSetting(), persist: false, semanticFocus: null);
        RefreshNativeContent(vm);
        ((View)root).Hide();
        ((View)root).RaiseToTop();
    }

    public static FrameRendererSurface Attach(Layout host, MultiViewModel vm)
    {
        if (host == null || vm == null) return null;
        return new FrameRendererSurface(host, vm);
    }

    public void RefreshNativeContent(MultiViewModel vm)
    {
        if (disposed ||
            galleryAppCards.Count != 6 || galleryAppLabels.Count != 6 ||
            galleryContinueCards.Count != 3 || cinemaAppCards.Count != 6 ||
            cinemaAppLabels.Count != 6 || cinemaContinueCards.Count != 5 ||
            nativeAppActionBindings.Count != 5 ||
            nativeContinueActionBindings.Count != 5)
            return;
        latestVm = vm;

        Tile liveTv = NativeAppTraversal.ExtractExactLiveTv(vm);
        NativeLiveTvSelectionBound = liveTv != null && liveTvActionBinding.Bind(
            liveTv, NativeLeafKind.LiveTvLauncher);
        if (!NativeLiveTvSelectionBound) liveTvActionBinding.Unbind();
        NativeAppTraversal.TryReadLiveTvPresentation(
            liveTv, out NativeAppPresentation livePresentation);
        // Live TV uses the project-owned ImageGen artwork. Samsung's native
        // presentation points at a tiny device glyph that does not suit either
        // source-owned card size.
        galleryAppCards[0].Update(
            presentation: null, available: true,
            fallbackArtworkPath: LiveTvArtworkPath);
        cinemaAppCards[0].Update(
            presentation: null, available: true,
            fallbackArtworkPath: LiveTvArtworkPath);
        string liveTitle = String.IsNullOrWhiteSpace(livePresentation?.Title)
            ? "Live TV"
            : livePresentation.Title;
        UpdateAppLabel(galleryAppLabels, 0, liveTitle);
        UpdateAppLabel(cinemaAppLabels, 0, liveTitle);

        IReadOnlyList<Tile> appLeaves = NativeAppTraversal.ExtractOrdered(vm);
        for (int i = 0; i < nativeAppActionBindings.Count; i++)
        {
            NativeActionBinding binding = nativeAppActionBindings[i];
            Tile candidate = i < appLeaves.Count ? appLeaves[i] : null;
            bool bound = candidate != null && binding.Bind(
                candidate, NativeLeafKind.WebAppLauncher);
            if (!bound) binding.Unbind();
            NativeAppPresentation presentation = null;
            bool hasPresentation = candidate != null &&
                NativeAppTraversal.TryReadPresentation(
                    candidate, out presentation);
            bool available = bound && hasPresentation;
            int logicalSlot = i + 1;
            galleryAppCards[logicalSlot].Update(presentation, available);
            cinemaAppCards[logicalSlot].Update(presentation, available);
            SetItemAvailability(galleryAppItems, logicalSlot, available);
            SetItemAvailability(cinemaAppItems, logicalSlot, available);
            string title = available ? presentation.Title : String.Empty;
            UpdateAppLabel(galleryAppLabels, logicalSlot, title);
            UpdateAppLabel(cinemaAppLabels, logicalSlot, title);
        }

        IReadOnlyList<Tile> continueLeaves =
            NativeContinueWatchingTraversal.ExtractOrdered(vm);
        for (int i = 0; i < nativeContinueActionBindings.Count; i++)
        {
            NativeActionBinding binding = nativeContinueActionBindings[i];
            Tile candidate = i < continueLeaves.Count ? continueLeaves[i] : null;
            bool bound = candidate != null && binding.Bind(
                candidate, NativeLeafKind.ContinueWatching);
            if (!bound) binding.Unbind();

            continuePresentations[i] = null;
            bool hasPresentation = candidate != null &&
                NativeContinueWatchingTraversal.TryReadPresentation(
                    candidate, out continuePresentations[i]);
            bool available = bound && hasPresentation;

            SetItemAvailability(cinemaContinueItems, i, available);
            cinemaContinueCards[i].Update(continuePresentations[i], available);
            if (i < galleryContinueItems.Count)
            {
                SetItemAvailability(galleryContinueItems, i, available);
                galleryContinueCards[i].Update(
                    continuePresentations[i], available);
            }
        }

        RebuildActiveItems();
        int nextHero = FirstAvailableContinueOrdinal();
        if (heroSourceOrdinal >= 0 && heroSourceOrdinal < cinemaContinueItems.Count &&
            cinemaContinueItems[heroSourceOrdinal].Available)
            nextHero = heroSourceOrdinal;
        ApplyCinemaHero(nextHero);
        if (shown && !OwnsCurrentFocus) TakeFocus();
    }

    public void ApplyTheme(ScaffoldTheme theme)
    {
        string semanticFocus = shown ? GetFocusedOwnedItemId() : null;
        SetTheme(theme, persist: theme != currentTheme, semanticFocus);
        if (!disposed && latestVm != null) RefreshNativeContent(latestVm);
    }

    private void SetTheme(ScaffoldTheme theme, bool persist, string semanticFocus)
    {
        if (disposed || gallery == null || cinema == null ||
            galleryAppsRail == null || galleryContinueRail == null ||
            cinemaAppsRail == null || cinemaContinueRail == null)
            return;
        currentTheme = theme;
        if (theme == ScaffoldTheme.Cinema)
        {
            ((View)gallery).Hide();
            ((View)galleryAppsRail).Hide();
            ((View)galleryContinueRail).Hide();
            ((View)cinema).Show();
            ((View)cinemaAppsRail).Show();
            ((View)cinemaContinueRail).Show();
        }
        else
        {
            ((View)cinema).Hide();
            ((View)cinemaAppsRail).Hide();
            ((View)cinemaContinueRail).Hide();
            ((View)gallery).Show();
            ((View)galleryAppsRail).Show();
            ((View)galleryContinueRail).Show();
            selectionOverlay?.Hide();
        }
        RebuildActiveItems();
        if (persist) WriteThemeSettingAtomic(theme);
        UpdateFocusColors();
        if (shown)
        {
            bool restored = !String.IsNullOrEmpty(semanticFocus) &&
                FocusItemById(semanticFocus);
            if (!restored) TakeFocus();
        }
        ((View)root).RaiseToTop();
    }

    public bool Show()
    {
        if (disposed || root == null)
        {
            LastSetFocusResult = false;
            FocusDebugState = "show-unavailable";
            return false;
        }
        shown = true;
        previousFocus = FocusManager.Instance.GetCurrentFocusView();
        ((View)root).Show();
        ((View)root).RaiseToTop();
        return TakeFocus();
    }

    public bool TakeFocus()
    {
        if (currentTheme == ScaffoldTheme.Cinema)
        {
            int ordinal = FirstAvailableContinueOrdinal();
            if (ordinal >= 0 && FocusItemById("Continue Watching " + (ordinal + 1)))
                return true;
        }
        return FocusItemById("Live TV");
    }

    public void Hide()
    {
        if (disposed || root == null) return;
        shown = false;
        focusOverlay?.Hide();
        focusInnerOverlay?.Hide();
        selectionOverlay?.Hide();
        ((View)root).Hide();
        RestorePreviousFocus();
    }

    public void Dispose()
    {
        if (disposed) return;
        disposed = true;
        shown = false;
        DetachInputHandlers(galleryItems);
        DetachInputHandlers(cinemaItems);
        DetachInputHandlers(galleryContinueItems);
        DetachInputHandlers(galleryAppItems);
        DetachInputHandlers(cinemaContinueItems);
        DetachInputHandlers(cinemaAppItems);
        foreach (NativeActionBinding binding in nativeAppActionBindings)
            binding.Dispose();
        foreach (NativeActionBinding binding in nativeContinueActionBindings)
            binding.Dispose();
        liveTvActionBinding.Dispose();
        RestorePreviousFocus();
        if (root != null)
        {
            ((View)root).Unparent();
            ((BaseHandle)root).Dispose();
        }
        root = null;
        gallery = null;
        cinema = null;
        galleryAppsRail = null;
        galleryContinueRail = null;
        cinemaAppsRail = null;
        cinemaContinueRail = null;
        focusOverlay = null;
        focusInnerOverlay = null;
        selectionOverlay = null;
        cinemaHeroFallbackImage = null;
        cinemaHeroImage = null;
        cinemaHeroEyebrow = null;
        cinemaHeroTitle = null;
        cinemaHeroSubtitle = null;
        cinemaHeroPlayMark = null;
        cinemaHeroResume = null;
        cinemaHeroProgressFill = null;
        latestVm = null;
        NativeLiveTvSelectionBound = false;
        activeItems.Clear();
        galleryItems.Clear();
        cinemaItems.Clear();
        galleryContinueItems.Clear();
        galleryContinueCards.Clear();
        galleryAppItems.Clear();
        galleryAppCards.Clear();
        galleryAppLabels.Clear();
        cinemaContinueItems.Clear();
        cinemaContinueCards.Clear();
        cinemaAppItems.Clear();
        cinemaAppCards.Clear();
        cinemaAppLabels.Clear();
        nativeAppActionBindings.Clear();
        nativeContinueActionBindings.Clear();
    }

    private Layout BuildGallery()
    {
        Layout layout = NewLayout("Frame.PageSurface.Gallery", 0f, 0f, 1920f, 1080f);

        // The stock Samsung rail occupies x=0..111. Every painted Gallery pixel
        // starts at x=112 so the rail remains visible and interactive.
        Add(layout, Plate("Gallery.Canvas", 112f, 0f, 1808f, 1080f,
            0.027f, 0.075f, 0.094f, 1f, false));
        Add(layout, ExternalImage("Gallery.Artwork", GalleryArtworkPath,
            112f, 0f, 1808f, 1080f, false));

        // NUI's static alpha bands form a deterministic bottom fade without a
        // glass panel or a placeholder card over the owner-selected artwork.
        Add(layout, Plate("Gallery.Scrim.1", 112f, 500f, 1808f, 96f,
            0.027f, 0.075f, 0.094f, 0.08f, false));
        Add(layout, Plate("Gallery.Scrim.2", 112f, 596f, 1808f, 72f,
            0.027f, 0.075f, 0.094f, 0.18f, false));
        Add(layout, Plate("Gallery.Scrim.3", 112f, 668f, 1808f, 72f,
            0.027f, 0.075f, 0.094f, 0.34f, false));
        Add(layout, Plate("Gallery.Scrim.4", 112f, 740f, 1808f, 84f,
            0.027f, 0.075f, 0.094f, 0.54f, false));
        Add(layout, Plate("Gallery.Scrim.5", 112f, 824f, 1808f, 96f,
            0.027f, 0.075f, 0.094f, 0.74f, false));
        Add(layout, Plate("Gallery.Scrim.6", 112f, 920f, 1808f, 160f,
            0.027f, 0.075f, 0.094f, 0.90f, false));

        Add(layout, Label("Blue Hour, Catskills", 168f, 58f, 620f, 50f, 30));
        Add(layout, Label("Private collection", 168f, 102f, 420f, 38f, 21,
            centered: false, secondary: true));
        Add(layout, Label("Apps", 168f, 716f, 720f, 48f, 30));
        Add(layout, Label("Continue Watching", 999f, 716f, 700f, 48f, 30));
        Add(layout, Plate("Gallery.DockDivider", 970f, 778f, 1f, 190f,
            0.70f, 0.75f, 0.75f, 0.34f, false));
        AddThemeControl(layout, galleryItems, "Cinema",
            1608f, 58f, 248f, 52f, 0);
        return layout;
    }

    private Layout BuildCinema()
    {
        Layout layout = NewLayout("Frame.PageSurface.Cinema", 0f, 0f, 1920f, 1080f);
        Add(layout, Plate("Cinema.Canvas", 112f, 0f, 1808f, 1080f,
            0.031f, 0.043f, 0.051f, 1f, false));

        cinemaHeroFallbackImage = ExternalImage("Cinema.HeroFallback",
            GalleryArtworkPath, 112f, 0f, 1808f, 842f, false);
        cinemaHeroFallbackImage.FittingMode = FittingModeType.ShrinkToFit;
        Add(layout, cinemaHeroFallbackImage);

        cinemaHeroImage = DynamicImage("Cinema.HeroArtwork",
            112f, 0f, 1808f, 842f);
        cinemaHeroImage.Hide();
        Add(layout, cinemaHeroImage);

        // Deterministic static plates approximate the concept's protected-text
        // gradient without depending on a shader or a remote hero asset.
        Add(layout, Plate("Cinema.LeftScrim.1", 112f, 0f, 488f, 842f,
            0.031f, 0.043f, 0.051f, 0.94f, false));
        Add(layout, Plate("Cinema.LeftScrim.2", 600f, 0f, 280f, 842f,
            0.031f, 0.043f, 0.051f, 0.76f, false));
        Add(layout, Plate("Cinema.LeftScrim.3", 880f, 0f, 281f, 842f,
            0.031f, 0.043f, 0.051f, 0.38f, false));
        Add(layout, Plate("Cinema.LeftScrim.4", 1161f, 0f, 361f, 842f,
            0.031f, 0.043f, 0.051f, 0.10f, false));
        Add(layout, Plate("Cinema.BottomScrim.1", 112f, 480f, 1808f, 120f,
            0.063f, 0.090f, 0.102f, 0.10f, false));
        Add(layout, Plate("Cinema.BottomScrim.2", 112f, 600f, 1808f, 80f,
            0.063f, 0.090f, 0.102f, 0.26f, false));
        Add(layout, Plate("Cinema.BottomScrim.3", 112f, 680f, 1808f, 80f,
            0.063f, 0.090f, 0.102f, 0.52f, false));
        Add(layout, Plate("Cinema.BottomScrim.4", 112f, 760f, 1808f, 82f,
            0.063f, 0.090f, 0.102f, 0.84f, false));

        cinemaHeroEyebrow = CinemaLabel("CONTINUE WATCHING",
            168f, 74f, 620f, 28f, 18, Bronze);
        cinemaHeroTitle = CinemaLabel("Continue Watching",
            168f, 106f, 800f, 82f, 50, Ivory);
        cinemaHeroSubtitle = CinemaLabel("Choose a title below",
            168f, 188f, 720f, 42f, 24, SecondaryIvory);
        Add(layout, cinemaHeroEyebrow);
        Add(layout, cinemaHeroTitle);
        Add(layout, cinemaHeroSubtitle);

        Add(layout, Plate("Cinema.ProgressTrack", 168f, 245f, 420f, 8f,
            0.722f, 0.690f, 0.655f, 0.28f, false));
        cinemaHeroProgressFill = Plate("Cinema.ProgressFill", 168f, 245f, 0f, 8f,
            0.780f, 0.545f, 0.337f, 1f, false);
        Add(layout, cinemaHeroProgressFill);
        cinemaHeroPlayMark = CinemaLabel("▶", 168f, 267f, 28f, 32f, 20, Bronze);
        cinemaHeroResume = CinemaLabel("Select a title to resume",
            200f, 267f, 520f, 32f, 21, Ivory);
        Add(layout, cinemaHeroPlayMark);
        Add(layout, cinemaHeroResume);
        AddThemeControl(layout, cinemaItems, "Gallery",
            1608f, 58f, 248f, 52f, 0);
        return layout;
    }

    private Layout BuildGalleryAppsRail()
    {
        Layout rail = NewLayout("Frame.PageSurface.GalleryAppsRail",
            0f, 0f, 1920f, 1080f);
        var liveTv = new AppCard("GalleryAppsRail.LiveTV",
            168f, 780f, 112f, 112f, 24f);
        Add(rail, (View)(object)liveTv.Root);
        galleryAppCards.Add(liveTv);
        RegisterFocusItem(galleryAppItems, (View)(object)liveTv.Root, "Live TV",
            168f, 780f, 112f, 112f, true, false, true, 0);

        for (int i = 0; i < 5; i++)
        {
            int logicalSlot = i + 1;
            float x = 168f + logicalSlot * 132f;
            var card = new AppCard("GalleryAppsRail.Card." +
                (logicalSlot + 1), x, 780f, 112f, 112f, 24f);
            Add(rail, (View)(object)card.Root);
            galleryAppCards.Add(card);
            RegisterFocusItem(galleryAppItems, (View)(object)card.Root,
                "App " + (logicalSlot + 1), x, 780f, 112f, 112f,
                true, false, false, logicalSlot);
        }

        for (int i = 0; i < 6; i++)
        {
            float x = 168f + i * 132f;
            TextBox label = Label(i == 0 ? "Live TV" : String.Empty,
                x - 16f, 907f, 144f, 42f, 20, centered: true);
            label.Name = "GalleryAppsRail.Label." + (i + 1);
            galleryAppLabels.Add(label);
            if (i > 0) label.Hide();
            Add(rail, label);
        }
        return rail;
    }

    private Layout BuildGalleryContinueWatchingRail()
    {
        Layout rail = NewLayout("Frame.PageSurface.GalleryContinueWatchingRail",
            0f, 0f, 1920f, 1080f);
        for (int i = 0; i < 3; i++)
        {
            float x = 999f + i * 284f;
            var card = new ContinueWatchingCard(
                "GalleryContinueWatching.Card." + (i + 1),
                x, 780f, 260f, 146f, 18f, cinemaStyle: false);
            Add(rail, (View)(object)card.Root);
            galleryContinueCards.Add(card);
            RegisterFocusItem(galleryContinueItems, (View)(object)card.Root,
                "Continue Watching " + (i + 1), x, 780f, 260f, 146f,
                false, true, false, i);
        }
        return rail;
    }

    private Layout BuildCinemaAppsRail()
    {
        Layout rail = NewLayout("Frame.PageSurface.CinemaAppsRail",
            0f, 0f, 1920f, 1080f);
        Add(rail, Plate("Cinema.AppShelf", 112f, 842f, 1808f, 238f,
            0.063f, 0.090f, 0.102f, 1f, false));
        Add(rail, Plate("Cinema.AppShelfDivider", 112f, 842f, 1808f, 1f,
            0.153f, 0.192f, 0.212f, 1f, false));
        Add(rail, CinemaLabel("Apps", 168f, 850f, 300f, 46f, 24, Ivory));

        var liveTv = new AppCard("CinemaAppsRail.LiveTV",
            176f, 904f, 96f, 96f, 22f);
        Add(rail, (View)(object)liveTv.Root);
        cinemaAppCards.Add(liveTv);
        RegisterFocusItem(cinemaAppItems, (View)(object)liveTv.Root, "Live TV",
            176f, 904f, 96f, 96f, true, false, true, 0);

        for (int i = 0; i < 5; i++)
        {
            int logicalSlot = i + 1;
            float x = 176f + logicalSlot * 134f;
            var card = new AppCard("CinemaAppsRail.Card." + (logicalSlot + 1),
                x, 904f, 96f, 96f, 22f);
            Add(rail, (View)(object)card.Root);
            cinemaAppCards.Add(card);
            RegisterFocusItem(cinemaAppItems, (View)(object)card.Root,
                "App " + (logicalSlot + 1), x, 904f, 96f, 96f,
                true, false, false, logicalSlot);
        }

        for (int i = 0; i < 6; i++)
        {
            float x = 168f + i * 134f;
            TextBox label = CinemaLabel(i == 0 ? "Live TV" : String.Empty,
                x, 1008f, 112f, 28f, 18, SecondaryIvory, centered: true);
            label.Name = "CinemaAppsRail.Label." + (i + 1);
            cinemaAppLabels.Add(label);
            if (i > 0) label.Hide();
            Add(rail, label);
        }
        return rail;
    }

    private Layout BuildCinemaContinueWatchingRail()
    {
        Layout rail = NewLayout("Frame.PageSurface.CinemaContinueWatchingRail",
            0f, 0f, 1920f, 1080f);
        for (int i = 0; i < 5; i++)
        {
            float x = 168f + i * 328f;
            var card = new ContinueWatchingCard(
                "CinemaContinueWatching.Card." + (i + 1),
                x, 590f, 304f, 171f, 14f, cinemaStyle: true);
            Add(rail, (View)(object)card.Root);
            cinemaContinueCards.Add(card);
            RegisterFocusItem(cinemaContinueItems, (View)(object)card.Root,
                "Continue Watching " + (i + 1), x, 590f, 304f, 171f,
                false, true, false, i);
        }
        return rail;
    }

    private void AddFeatureCard(Layout parent, List<FocusItem> list, string title, float x, float y,
        float width, float height, float r, float g, float b, int ordinal)
    {
        View card = Plate("Card." + title.Replace(" ", string.Empty), x, y, width, height, r, g, b, 0.82f, true);
        Add(parent, card);
        Add(parent, Label(title, x + 30f, y + 26f, width - 60f, 56f, 25));
        RegisterFocusItem(list, card, title, x, y, width, height,
            false, false,
            string.Equals(title, "Live TV", StringComparison.Ordinal), ordinal);
    }

    private void AddThemeControl(Layout parent, List<FocusItem> list, string themeName,
        float x, float y, float width, float height, int ordinal)
    {
        View control = Plate("Theme." + themeName, x, y, width, height,
            0.16f, 0.19f, 0.22f, 0.94f, true);
        Add(parent, control);
        Add(parent, Label("Switch to " + themeName, x + 18f, y + 8f,
            width - 36f, height - 12f, 18, centered: true));
        RegisterFocusItem(list, control, ThemeControlId, x, y, width, height,
            false, false, false, ordinal);
    }

    private static Layout NewLayout(string name, float x, float y, float width, float height)
    {
        return new Layout
        {
            Name = name,
            PositionX = x,
            PositionY = y,
            SizeWidth = width,
            SizeHeight = height,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            BackgroundColor = Color.Transparent,
            Focusable = false
        };
    }

    private static View Plate(string name, float x, float y, float width, float height,
        float r, float g, float b, float alpha, bool focusable)
    {
        return new View
        {
            Name = name,
            PositionX = x,
            PositionY = y,
            SizeWidth = width,
            SizeHeight = height,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            BackgroundColor = new Color(r, g, b, alpha),
            Focusable = focusable
        };
    }

    private static ImageView ExternalImage(string name, string path, float x, float y,
        float width, float height, bool focusable)
    {
        return new ImageView(path)
        {
            Name = name,
            PositionX = x,
            PositionY = y,
            SizeWidth = width,
            SizeHeight = height,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            BackgroundColor = Color.Transparent,
            FittingMode = FittingModeType.Fill,
            Focusable = focusable
        };
    }

    private static ImageView DynamicImage(string name, float x, float y,
        float width, float height)
    {
        return new ImageView
        {
            Name = name,
            PositionX = x,
            PositionY = y,
            SizeWidth = width,
            SizeHeight = height,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            BackgroundColor = Color.Transparent,
            FittingMode = FittingModeType.ScaleToFill,
            Focusable = false
        };
    }

    private static View FocusRing(string name, float borderWidth, Color borderColor)
    {
        return new View
        {
            Name = name,
            PositionX = 0f,
            PositionY = 0f,
            SizeWidth = 1f,
            SizeHeight = 1f,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            BackgroundColor = Color.Transparent,
            Focusable = false,
            CornerRadius = new Vector4(24f, 24f, 24f, 24f),
            CornerRadiusPolicy = VisualTransformPolicyType.Absolute,
            BorderlineWidth = borderWidth,
            BorderlineColor = borderColor,
            BorderlineOffset = 0f
        };
    }

    private static TextBox Label(string text, float x, float y, float width, float height,
        int pointSize, bool centered = false, bool secondary = false)
    {
        TextBox label = new TextBox
        {
            Name = "Label." + text.Replace(" ", string.Empty),
            Text = text,
            PointSize = pointSize,
            PositionX = x,
            PositionY = y,
            SizeWidth = width,
            SizeHeight = height,
            PositionUsesPivotPoint = true,
            ParentOrigin = ParentOrigin.TopLeft,
            PivotPoint = PivotPoint.TopLeft,
            Focusable = false
        };
        ((Component)label).ThemeColor["TextColor"].ColorChip = "CC_Basic1100";
        if (secondary) label.Opacity = 0.74f;
        if (centered) label.HorizontalAlign = HorizontalAlignment.Center;
        label.VerticalAlign = VerticalAlignment.Center;
        return label;
    }

    private static TextBox CinemaLabel(string text, float x, float y, float width,
        float height, int pointSize, Color color, bool centered = false)
    {
        TextBox label = Label(text, x, y, width, height, pointSize, centered);
        label.TextWeight = "SamsungOne";
#pragma warning disable CS0618
        label.TextColor = color;
#pragma warning restore CS0618
        return label;
    }

    private static void Add(Layout parent, View child)
    {
        ((Container)parent).Add(child);
    }

    private void RegisterFocusItem(List<FocusItem> list, View view, string id,
        float x, float y, float width, float height, bool isApp,
        bool isContinueWatching, bool isLiveTv, int ordinal)
    {
        FocusItem item = new FocusItem(view, id, x, y, width, height,
            isApp, isContinueWatching, isLiveTv, ordinal);
        list.Add(item);
        view.Focusable = item.Available;
        view.KeyEvent += OnItemKeyEvent;
        view.FocusGained += OnItemFocusGained;
        view.FocusLost += OnItemFocusLost;
    }

    private void DetachInputHandlers(List<FocusItem> items)
    {
        foreach (FocusItem item in items)
        {
            item.View.KeyEvent -= OnItemKeyEvent;
            item.View.FocusGained -= OnItemFocusGained;
            item.View.FocusLost -= OnItemFocusLost;
        }
    }

    private void RebuildActiveItems()
    {
        activeItems.Clear();
        List<FocusItem> featureItems = currentTheme == ScaffoldTheme.Cinema
            ? cinemaItems
            : galleryItems;
        activeItems.AddRange(featureItems.FindAll(item => item.Available));
        activeItems.AddRange(ActiveAppItems.FindAll(item => item.Available));
        activeItems.AddRange(ActiveContinueItems.FindAll(item => item.Available));
        ConfigureExplicitFocusGraph();
    }

    private List<FocusItem> ActiveAppItems =>
        currentTheme == ScaffoldTheme.Cinema ? cinemaAppItems : galleryAppItems;

    private List<FocusItem> ActiveContinueItems =>
        currentTheme == ScaffoldTheme.Cinema
            ? cinemaContinueItems
            : galleryContinueItems;

    private bool FocusItemAt(int index)
    {
        if (!shown || activeItems.Count == 0)
        {
            LastSetFocusResult = false;
            FocusDebugState = "focus-unavailable";
            return false;
        }
        if (index < 0) index = 0;
        if (index >= activeItems.Count) index = activeItems.Count - 1;
        FocusItem target = activeItems[index];
        bool result;
        try
        {
            result = FocusManager.Instance.SetCurrentFocusView(target.View);
        }
        catch
        {
            result = false;
        }
        LastSetFocusResult = result;
        FocusDebugState = (result ? "accepted:" : "rejected:") + target.Id;
        if (result) ShowFocusOverlay(target);
        return result;
    }

    private bool FocusItemById(string id)
    {
        int index = activeItems.FindIndex(item =>
            string.Equals(item.Id, id, StringComparison.Ordinal));
        if (index >= 0) return FocusItemAt(index);
        LastSetFocusResult = false;
        FocusDebugState = "missing:" + id;
        return false;
    }

    private string GetFocusedOwnedItemId()
    {
        try
        {
            View focused = FocusManager.Instance.GetCurrentFocusView();
            FocusItem item = activeItems.Find(candidate => SameView(candidate.View, focused));
            return item?.Id;
        }
        catch
        {
            return null;
        }
    }

    private void OnItemFocusGained(object sender, EventArgs args)
    {
        FocusItem item = activeItems.Find(candidate => SameView(candidate.View, sender));
        if (item != null)
        {
            if (item.IsContinueWatching)
            {
                if (currentTheme == ScaffoldTheme.Cinema)
                    ApplyCinemaHero(item.Ordinal);
            }
            ShowFocusOverlay(item);
        }
    }

    private void OnItemFocusLost(object sender, EventArgs args)
    {
        focusOverlay?.Hide();
        focusInnerOverlay?.Hide();
    }

    private void ShowFocusOverlay(FocusItem item)
    {
        if (focusOverlay == null || focusInnerOverlay == null) return;
        if (currentTheme == ScaffoldTheme.Gallery)
        {
            float galleryRadius = item.IsApp ? 24f : 18f;
            focusOverlay.PositionX = item.X - 5f;
            focusOverlay.PositionY = item.Y - 5f;
            focusOverlay.SizeWidth = item.Width + 10f;
            focusOverlay.SizeHeight = item.Height + 10f;
            focusOverlay.CornerRadius = new Vector4(
                galleryRadius + 5f, galleryRadius + 5f,
                galleryRadius + 5f, galleryRadius + 5f);
            focusInnerOverlay.PositionX = item.X + 2f;
            focusInnerOverlay.PositionY = item.Y + 2f;
            focusInnerOverlay.SizeWidth = item.Width - 4f;
            focusInnerOverlay.SizeHeight = item.Height - 4f;
            focusInnerOverlay.CornerRadius = new Vector4(
                galleryRadius - 2f, galleryRadius - 2f,
                galleryRadius - 2f, galleryRadius - 2f);
            focusOverlay.Show();
            focusOverlay.RaiseToTop();
            focusInnerOverlay.Show();
            focusInnerOverlay.RaiseToTop();
            return;
        }
        float radius = item.IsApp ? 22f : (item.IsContinueWatching ? 14f : 18f);
        focusOverlay.PositionX = item.X;
        focusOverlay.PositionY = item.Y;
        focusOverlay.SizeWidth = item.Width;
        focusOverlay.SizeHeight = item.Height;
        focusOverlay.CornerRadius = new Vector4(
            radius, radius, radius, radius);
        focusInnerOverlay.PositionX = item.X + 4f;
        focusInnerOverlay.PositionY = item.Y + 4f;
        focusInnerOverlay.SizeWidth = item.Width - 8f;
        focusInnerOverlay.SizeHeight = item.Height - 8f;
        focusInnerOverlay.CornerRadius = new Vector4(
            Math.Max(0f, radius - 4f), Math.Max(0f, radius - 4f),
            Math.Max(0f, radius - 4f), Math.Max(0f, radius - 4f));
        focusOverlay.Show();
        focusOverlay.RaiseToTop();
        focusInnerOverlay.Show();
        focusInnerOverlay.RaiseToTop();
    }

    private bool OnItemKeyEvent(object sender, View.KeyEventArgs args)
    {
        if ((int)args.Key.State > 0) return true;
        int index = activeItems.FindIndex(item => SameView(item.View, sender));
        if (index < 0) return false;

        switch (args.Key.KeyPressedName)
        {
            case "Left":
                if (!FocusLinked(activeItems[index], "Left"))
                    StockNavigationRequested?.Invoke();
                return true;
            case "Right":
                FocusLinked(activeItems[index], "Right");
                return true;
            case "Up":
                FocusLinked(activeItems[index], "Up");
                return true;
            case "Down":
                FocusLinked(activeItems[index], "Down");
                return true;
            case "Return":
            case "KP_Enter":
                FocusItem selected = activeItems[index];
                int nativeAppOrdinal = selected.Ordinal - 1;
                if (selected.IsLiveTv)
                {
                    bool selectedNatively = NativeLiveTvSelectionBound &&
                        liveTvActionBinding.Select();
                    if (!selectedNatively)
                        LiveTvRequested?.Invoke();
                }
                else if (selected.IsApp && nativeAppOrdinal >= 0 &&
                    nativeAppOrdinal < nativeAppActionBindings.Count &&
                    nativeAppActionBindings[nativeAppOrdinal].IsBound)
                {
                    nativeAppActionBindings[nativeAppOrdinal].Select();
                }
                else if (selected.IsContinueWatching && selected.Ordinal >= 0 &&
                    selected.Ordinal < nativeContinueActionBindings.Count &&
                    nativeContinueActionBindings[selected.Ordinal].IsBound)
                {
                    nativeContinueActionBindings[selected.Ordinal].Select();
                }
                else if (string.Equals(selected.Id, ThemeControlId, StringComparison.Ordinal))
                {
                    ApplyTheme(currentTheme == ScaffoldTheme.Gallery
                        ? ScaffoldTheme.Cinema
                        : ScaffoldTheme.Gallery);
                }
                else if (string.Equals(selected.Id, "Art Mode", StringComparison.Ordinal) ||
                    string.Equals(selected.Id, "SmartThings", StringComparison.Ordinal))
                {
                    StockNavigationRequested?.Invoke();
                }
                else
                {
                    Selected?.Invoke(selected.Id);
                }
                return true;
            case "XF86Back":
                bool backHandled = BackRequested != null;
                BackRequested?.Invoke();
                return backHandled;
            default:
                return false;
        }
    }

    private bool FocusLinked(FocusItem current, string direction)
    {
        View target = direction switch
        {
            "Left" => current.View.LeftFocusableView,
            "Right" => current.View.RightFocusableView,
            "Up" => current.View.UpFocusableView,
            "Down" => current.View.DownFocusableView,
            _ => null
        };
        if (target == null) return false;
        int index = activeItems.FindIndex(item => SameView(item.View, target));
        return index >= 0 && FocusItemAt(index);
    }

    private void ConfigureExplicitFocusGraph()
    {
        foreach (FocusItem item in activeItems)
        {
            item.View.LeftFocusableView = null;
            item.View.RightFocusableView = null;
            item.View.UpFocusableView = null;
            item.View.DownFocusableView = null;
        }

        List<FocusItem> apps = ActiveAppItems.FindAll(item => item.Available);
        List<FocusItem> watching = ActiveContinueItems.FindAll(item => item.Available);
        List<FocusItem> features = (currentTheme == ScaffoldTheme.Cinema
            ? cinemaItems
            : galleryItems).FindAll(item => item.Available);
        LinkHorizontal(apps);
        LinkHorizontal(watching);
        LinkHorizontal(features);

        if (features.Count > 0)
        {
            FocusItem theme = features[0];
            List<FocusItem> upperTargets = watching.Count > 0 ? watching : apps;
            FocusItem down = NearestByCenter(
                upperTargets, theme.X + theme.Width / 2f);
            if (down != null) theme.View.DownFocusableView = down.View;

            if (currentTheme == ScaffoldTheme.Gallery)
            {
                foreach (FocusItem item in apps)
                    item.View.UpFocusableView = theme.View;
                foreach (FocusItem item in watching)
                    item.View.UpFocusableView = theme.View;
            }
            else
            {
                foreach (FocusItem item in watching)
                    item.View.UpFocusableView = theme.View;
            }
        }

        if (currentTheme == ScaffoldTheme.Gallery)
        {
            if (apps.Count > 0 && watching.Count > 0)
            {
                apps[apps.Count - 1].View.RightFocusableView = watching[0].View;
                watching[0].View.LeftFocusableView = apps[apps.Count - 1].View;
            }
            return;
        }

        foreach (FocusItem item in watching)
        {
            FocusItem nearest = NearestByCenter(apps, item.X + item.Width / 2f);
            if (nearest != null) item.View.DownFocusableView = nearest.View;
        }
        foreach (FocusItem item in apps)
        {
            FocusItem nearest = NearestByCenter(watching, item.X + item.Width / 2f);
            if (nearest != null) item.View.UpFocusableView = nearest.View;
        }
    }

    private static void LinkHorizontal(List<FocusItem> items)
    {
        for (int i = 0; i < items.Count; i++)
        {
            items[i].View.LeftFocusableView = i > 0 ? items[i - 1].View : null;
            items[i].View.RightFocusableView = i + 1 < items.Count
                ? items[i + 1].View
                : null;
        }
    }

    private static FocusItem NearestByCenter(List<FocusItem> items, float centerX)
    {
        FocusItem nearest = null;
        float distance = Single.MaxValue;
        foreach (FocusItem candidate in items)
        {
            float candidateCenter = candidate.X + candidate.Width / 2f;
            float nextDistance = Math.Abs(candidateCenter - centerX);
            if (nextDistance < distance)
            {
                distance = nextDistance;
                nearest = candidate;
            }
        }
        return nearest;
    }

    private static void SetItemAvailability(
        List<FocusItem> items,
        int ordinal,
        bool available)
    {
        FocusItem item = items.Find(candidate => candidate.Ordinal == ordinal);
        if (item == null) return;
        item.Available = available;
        item.View.Focusable = available;
    }

    private static void UpdateAppLabel(
        List<TextBox> labels,
        int ordinal,
        string text)
    {
        if (ordinal < 0 || ordinal >= labels.Count) return;
        TextBox label = labels[ordinal];
        label.Text = text ?? String.Empty;
        if (String.IsNullOrWhiteSpace(label.Text)) label.Hide();
        else label.Show();
    }

    private int FirstAvailableContinueOrdinal()
    {
        FocusItem item = ActiveContinueItems.Find(candidate => candidate.Available);
        return item?.Ordinal ?? -1;
    }

    private void UpdateFocusColors()
    {
        if (focusOverlay == null || focusInnerOverlay == null) return;
        if (currentTheme == ScaffoldTheme.Cinema)
        {
            focusOverlay.BorderlineWidth = 4f;
            focusOverlay.BorderlineColor = Ivory;
            focusInnerOverlay.BorderlineColor =
                new Color(0.031f, 0.043f, 0.051f, 1f);
        }
        else
        {
            focusOverlay.BorderlineWidth = 5f;
            focusOverlay.BorderlineColor =
                new Color(0.373f, 0.871f, 0.910f, 1f);
            focusInnerOverlay.BorderlineColor =
                new Color(0.027f, 0.075f, 0.094f, 0.96f);
        }
    }

    private void ApplyCinemaHero(int ordinal)
    {
        if (cinemaHeroImage == null || cinemaHeroTitle == null ||
            cinemaHeroSubtitle == null || cinemaHeroEyebrow == null ||
            cinemaHeroResume == null || cinemaHeroProgressFill == null)
            return;

        bool hasSource = ordinal >= 0 && ordinal < cinemaContinueItems.Count &&
            cinemaContinueItems[ordinal].Available;
        ContinueWatchingPresentation presentation = hasSource
            ? continuePresentations[ordinal]
            : null;
        heroSourceOrdinal = hasSource ? ordinal : -1;

        if (presentation == null)
        {
            cinemaHeroEyebrow.Text = "CONTINUE WATCHING";
            cinemaHeroTitle.Text = "Continue Watching";
            cinemaHeroSubtitle.Text = "Choose a title below";
            cinemaHeroResume.Text = hasSource
                ? "Resume selected title"
                : "Select a title to resume";
            cinemaHeroProgressFill.SizeWidth = 0f;
            cinemaHeroImage.ResourceUrl = String.Empty;
            cinemaHeroImage.Hide();
            ShowSelectionOverlay(hasSource ? cinemaContinueItems[ordinal] : null);
            return;
        }

        cinemaHeroEyebrow.Text = String.IsNullOrWhiteSpace(presentation.AppName)
            ? "CONTINUE WATCHING"
            : "CONTINUE WATCHING  •  " + presentation.AppName.ToUpperInvariant();
        cinemaHeroTitle.Text = String.IsNullOrWhiteSpace(presentation.DisplayTitle)
            ? "Continue Watching"
            : presentation.DisplayTitle;

        string context = presentation.ProgramTitle;
        if (String.Equals(context, presentation.DisplayTitle,
            StringComparison.OrdinalIgnoreCase))
            context = String.Empty;
        if (String.IsNullOrWhiteSpace(context)) context = presentation.AppName;
        cinemaHeroSubtitle.Text = String.IsNullOrWhiteSpace(context)
            ? "Ready to resume"
            : context;

        cinemaHeroProgressFill.SizeWidth = 420f * presentation.ProgressFraction;
        cinemaHeroResume.Text = presentation.DurationSeconds > 0
            ? "Resume · " + FormatRemaining(presentation.RemainingSeconds) + " left"
            : "Resume";

        if (String.IsNullOrWhiteSpace(presentation.ArtworkPath))
        {
            cinemaHeroImage.ResourceUrl = String.Empty;
            cinemaHeroImage.Hide();
        }
        else
        {
            cinemaHeroImage.ResourceUrl = presentation.ArtworkPath;
            cinemaHeroImage.Show();
        }
        ShowSelectionOverlay(cinemaContinueItems[ordinal]);
    }

    private static string FormatRemaining(int seconds)
    {
        int minutes = Math.Max(0, (seconds + 59) / 60);
        if (minutes < 60) return minutes + " min";
        int hours = minutes / 60;
        int trailingMinutes = minutes % 60;
        return trailingMinutes == 0
            ? hours + " hr"
            : hours + " hr " + trailingMinutes + " min";
    }

    private void ShowSelectionOverlay(FocusItem item)
    {
        if (selectionOverlay == null || currentTheme != ScaffoldTheme.Cinema ||
            item == null || !item.IsContinueWatching)
        {
            selectionOverlay?.Hide();
            return;
        }
        selectionOverlay.PositionX = item.X - 6f;
        selectionOverlay.PositionY = item.Y - 6f;
        selectionOverlay.SizeWidth = item.Width + 12f;
        selectionOverlay.SizeHeight = item.Height + 12f;
        selectionOverlay.CornerRadius = new Vector4(20f, 20f, 20f, 20f);
        selectionOverlay.Show();
        selectionOverlay.RaiseToTop();
    }

    private static bool SameView(View expected, object candidate)
    {
        View actual = candidate as View;
        return expected != null && actual != null &&
            (BaseHandle)expected == (BaseHandle)actual;
    }

    private static ScaffoldTheme ReadThemeSetting()
    {
        try
        {
            FileInfo setting = new FileInfo(ThemeSettingPath);
            if (!setting.Exists || setting.Length <= 0 || setting.Length > 128)
                return DefaultTheme;

            string value = File.ReadAllText(ThemeSettingPath, Encoding.UTF8).Trim();
            if (string.Equals(value, "cinema", StringComparison.OrdinalIgnoreCase))
                return ScaffoldTheme.Cinema;
            if (string.Equals(value, "gallery", StringComparison.OrdinalIgnoreCase))
                return ScaffoldTheme.Gallery;
        }
        catch
        {
        }
        return DefaultTheme;
    }

    private static bool WriteThemeSettingAtomic(ScaffoldTheme theme)
    {
        string tempPath = ThemeSettingPath + ".tmp." + Guid.NewGuid().ToString("N");
        try
        {
            byte[] bytes = Encoding.UTF8.GetBytes(
                theme == ScaffoldTheme.Cinema ? "cinema\n" : "gallery\n");
            using (FileStream stream = new FileStream(
                tempPath, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                stream.Write(bytes, 0, bytes.Length);
                stream.Flush(flushToDisk: true);
            }
            File.Move(tempPath, ThemeSettingPath, overwrite: true);
            return true;
        }
        catch
        {
            try
            {
                if (File.Exists(tempPath)) File.Delete(tempPath);
            }
            catch
            {
            }
            return false;
        }
    }

    private void RestorePreviousFocus()
    {
        if (previousFocus == null) return;
        try
        {
            FocusManager.Instance.SetCurrentFocusView(previousFocus);
        }
        catch
        {
        }
        previousFocus = null;
    }
}
}
