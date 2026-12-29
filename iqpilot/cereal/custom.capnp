using Cxx = import "/include/c++.capnp";
$Cxx.namespace("cereal");

@0xb526ba661d550a59;



struct AlwaysOnLateral {
  state @0 :AlwaysOnLateralState;
  enabled @1 :Bool;
  active @2 :Bool;
  available @3 :Bool;

  enum AlwaysOnLateralState {
    disabled @0;
    paused @1;
    enabled @2;
    softDisabling @3;
    overriding @4;
  }
}

struct LeadData {
  dRel @0 :Float32;
  yRel @1 :Float32;
  vRel @2 :Float32;
  aRel @3 :Float32;
  vLead @4 :Float32;
  dPath @6 :Float32;
  vLat @7 :Float32;
  vLeadK @8 :Float32;
  aLeadK @9 :Float32;
  fcw @10 :Bool;
  status @11 :Bool;
  aLeadTau @12 :Float32;
  modelProb @13 :Float32;
  radar @14 :Bool;
  radarTrackId @15 :Int32 = -1;

  aLeadDEPRECATED @5 :Float32;
}

struct IQState @0xfb0932cf1bde8c5a {
  aol @0 :AlwaysOnLateral;

  enum AudibleAlert {
    none @0;

    engage @1;
    disengage @2;
    refuse @3;

    warningSoft @4;
    warningImmediate @5;

    prompt @6;
    promptRepeat @7;
    promptDistracted @8;

    reserved9 @9;
    reserved10 @10;
    reserved11 @11;
    reserved12 @12;
    reserved13 @13;
    reserved14 @14;
    reserved15 @15;
    reserved16 @16;
    reserved17 @17;
    reserved18 @18;
    reserved19 @19;
    reserved20 @20;
    reserved21 @21;
    reserved22 @22;
    reserved23 @23;
    reserved24 @24;
    reserved25 @25;
    reserved26 @26;
    reserved27 @27;
    reserved28 @28;
    reserved29 @29;
    reserved30 @30;

    promptSingleLow @31;
    promptSingleHigh @32;
    refuseUser @33;
    warningDriver @34;
  }
}

struct IQModelManager @0xe91d6987759290bb {
  activeBundle @0 :ModelBundle;
  selectedBundle @1 :ModelBundle;
  availableBundles @2 :List(ModelBundle);
  driveProfileSupported @3 :Bool;

  struct DownloadUri {
    uri @0 :Text;
    sha256 @1 :Text;
  }

  enum DownloadStatus {
    notDownloading @0;
    downloading @1;
    downloaded @2;
    cached @3;
    failed @4;
  }

  struct DownloadProgress {
    status @0 :DownloadStatus;
    progress @1 :Float32;
    eta @2 :UInt32;
  }

  struct Artifact {
    fileName @0 :Text;
    downloadUri @1 :DownloadUri;
    downloadProgress @2 :DownloadProgress;
  }

  struct Model {
    type @0 :Type;
    artifact @1 :Artifact;
    metadata @2 :Artifact;

    enum Type {
      supercombo @0;
      navigation @1;
      vision @2;
      policy @3;
      offPolicy @4;
      onPolicy @5;
      usbeMac @6;
    }
  }

  enum Runner {
    snpe @0;
    tinygrad @1;
    stock @2;
  }

  struct Override {
    key @0 :Text;
    value @1 :Text;
  }

  struct ModelBundle {
    index @0 :UInt32;
    internalName @1 :Text;
    displayName @2 :Text;
    models @3 :List(Model);
    status @4 :DownloadStatus;
    generation @5 :UInt32;
    environment @6 :Text;
    runner @7 :Runner;
    is20hz @8 :Bool;
    ref @9 :Text;
    minimumSelectorVersion @10 :UInt32;
    overrides @11 :List(Override);
  }
}

struct IQPlan @0xda401323ae805f2b {
  # retired field; keeps ordinal 0 and its pointer slot so older logs still parse
  reserved0 @0 :Data;
  longitudinalPlanSource @1 :LongitudinalPlanSource;
  iqNavState @2 :IQNavPlanState;
  speedLimit @3 :SpeedLimit;
  vTarget @4 :Float32;
  aTarget @5 :Float32;
  events @6 :List(IQOnroadEvent.Event);
  e2eAlerts @7 :E2eAlerts;
  distanceControl @8 :DistanceControl;
  accelBoost @9 :Float32;

  struct DistanceControl {
    enabled @0 :Bool;
    active @1 :Bool;
    inhibitionReason @2 :Text;
    targetTimeGap @3 :Float32;
    excessDistance @4 :Float32;
    requestedCorrection @5 :Float32;
    appliedCorrection @6 :Float32;
    originalAcceleration @7 :Float32;
    correctedAcceleration @8 :Float32;
    rampWeight @9 :Float32;
    desiredRelativeSpeed @10 :Float32;
    integralCorrection @11 :Float32;
  }

  struct IQNavPlanState {
    nav @0 :Nav;

    struct Nav {
      engaged @0 :Bool;
      provider @1 :IQNavState.LongitudinalProvider;
      state @2 :IQNavState.LongitudinalState;
      speedTarget @3 :Float32;
      accelTarget @4 :Float32;
      valid @5 :Bool;
    }
  }

  struct SpeedLimit {
    resolver @0 :Resolver;
    assist @1 :Assist;

    struct Resolver {
      speedLimit @0 :Float32;
      distToSpeedLimit @1 :Float32;
      source @2 :Source;
      speedLimitOffset @3 :Float32;
      speedLimitLast @4 :Float32;
      speedLimitFinal @5 :Float32;
      speedLimitFinalLast @6 :Float32;
      speedLimitValid @7 :Bool;
      speedLimitLastValid @8 :Bool;
    }

    struct Assist {
      state @0 :AssistState;
      enabled @1 :Bool;
      active @2 :Bool;
      vTarget @3 :Float32;
      aTarget @4 :Float32;
      overridden @5 :Bool;
    }

    enum Source {
      none @0;
      car @1;
      map @2;
    }

    enum AssistState {
      disabled @0;
      inactive @1;
      preActive @2;
      pending @3;
      adapting @4;
      active @5;
    }
  }

  enum LongitudinalPlanSource {
    cruise @0;
    nav @1;
    speedLimitAssist @2;
  }

  struct E2eAlerts {
    pathOpen @0 :Bool;
    leadPullaway @1 :Bool;
  }
}

struct IQOnroadEvent @0xf4621d3ee9233bc9 {
  events @0 :List(Event);

  struct Event {
    name @0 :EventName;

    enable @1 :Bool;
    noEntry @2 :Bool;
    warning @3 :Bool;
    userDisable @4 :Bool;
    softDisable @5 :Bool;
    immediateDisable @6 :Bool;
    preEnable @7 :Bool;
    permanent @8 :Bool;
    overrideLateral @10 :Bool;
    overrideLongitudinal @9 :Bool;
  }

  enum EventName {
    alcEngaged @0;
    alcDisengaged @1;
    alcEngagedSilent @2;
    alcDisengagedSilent @3;
    steerManually @4;
    speedManually @5;
    latMismatch @6;
    steeringOverrideReengageAlc @7;

    gearNotDriveSilent @8;
    reverseSilent @9;
    doorAjarSilent @10;
    seatbeltUnbuckledSilent @11;
    parkBrakeSilent @12;
    brakeHoldSilent @13;

    carModeMismatchNotice @14;
    pedalHeldNotice @15;

    modelTurnLeft @16;
    modelTurnRight @17;

    navTurnLeft @18;
    navTurnRight @19;
    navExitLeft @20;
    navExitRight @21;

    speedLimitPreActive @22;
    speedLimitActive @23;
    speedLimitChanged @24;
    speedLimitPending @25;
    speedCameraAhead @26;

    hyundaiRadarTracksConfirmed @27;
    experimentalToggled @28;
    e2eChime @29;

    constructionZoneDetectedDEPRECATED @30;

    modelUpdating @31;

    wideCamFaulty @32;

    lateralEdgeBlocked @33;
    driverCamFaulty @34;

    navKeepLeft @35;
    navKeepRight @36;

    navBlinkersDisabled @37;

    serviceMissing @38;
    serviceMissingSteeringOff @39;
    serviceStarting @40;
    steeringAlcEntryRefused @41;
    driverMonitoringStarting @42;
  }
}

struct IQCarParams @0xd4189b5c8aca9f78 {
  iqSafetyFlags @0 :Int16;
  flags @1 :UInt32;
  pcmCruiseSpeed @2 :Bool;
  enableGasInterceptor @3 :Bool;

  iqLateralNet @4 :LateralNet;
  longitudinalStoppingSpeedOverride @5 :Float32;
  stoppingDecelRateOverride @6 :Float32;
  longActiveWithGasOverride @7 :Bool;
  longitudinalActuation @8 :LongitudinalActuation;

  struct LongitudinalActuation {
    jerkControl @0 :JerkControl;
    comfortBand @1 :ComfortBand;
    maxJerkUp @2 :Float32;
    maxJerkDown @3 :Float32;

    enum JerkControl {
      software @0;
      nativeAsymmetric @1;
    }

    enum ComfortBand {
      none @0;
      asymmetric @1;
    }
  }

  struct LateralNet {
    fuzzyFingerprint @0 :Bool;
    model @1 :Model;

    struct Model {
      name @0 :Text;
      path @1 :Text;
    }
  }
}

struct IQCarControl @0xdc6c97009c7ba28f {
  aol @0 :AlwaysOnLateral;
  params @1 :List(Param);
  leadOne @2 :LeadData;
  leadTwo @3 :LeadData;
  angleOffsetDeg @4 :Float32;

  radarBlendActive @5 :Bool;
  radarEngageReq @6 :Bool;
  radarCancelReq @7 :Bool;
  useRadarAccel @8 :Bool;
  radarSetSpeedKph @9 :Float32;
  radarGapBars @10 :UInt8;
  longitudinalComfort @11 :LongitudinalComfort;

  struct LongitudinalComfort {
    valid @0 :Bool;
    jerkUp @1 :Float32;
    jerkDown @2 :Float32;
    accelDeviationAbove @3 :Float32;
    accelDeviationBelow @4 :Float32;
    comfortEnabled @5 :Bool;
    bypassJerkLimit @6 :Bool;
    bypassJerkDownLimit @7 :Bool;
  }

  struct Param {
    key @0 :Text;
    type @2 :ParamType;
    value @3 :Data;

    valueDEPRECATED @1 :Text;
  }

  enum ParamType {
    string @0;
    bool @1;
    int @2;
    float @3;
    time @4;
    json @5;
    bytes @6;
  }
}

struct IQBackupManager @0x9f371a75483cf0a3 {
  saveProgress @0 :Float32;
  loadProgress @1 :Float32;
  savePhase @2 :Phase;
  loadPhase @3 :Phase;
  activeSnapshot @4 :Snapshot;
  snapshotLog @5 :List(Snapshot);
  faultText @6 :Text;

  enum Phase {
    idle @0;
    completed @1;
    inProgress @2;
    failed @3;
  }

  struct BuildStamp {
    build @0 :UInt16;
    major @1 :UInt16;
    minor @2 :UInt16;
    patch @3 :UInt16;
    branch @4 :Text;
  }

  struct MetaField {
    value @0 :Text;
    key @1 :Text;
    tags @2 :List(Text);
  }

  struct Snapshot {
    version @0 :UInt32;
    isEncrypted @1 :Bool;
    deviceId @2 :Text;
    config @3 :Text;
    createdAt @4 :Text;
    updatedAt @5 :Text;
    iqpilotVersion @6 :BuildStamp;
    backupMetadata @7 :List(MetaField);
  }
}

struct IQCarState @0xb1c39318bb6bc2b3 {
  speedLimit @0 :Float32;
  accelPressed @1 :Bool;
  decelPressed @2 :Bool;
  alcOverrideAlert @3 :Bool;

  accRadarStaAdr @4 :UInt8;
  accRadarFehler @5 :Bool;
  slcSetSpeedRequestId @6 :UInt32;
  slcSetSpeedGestureId @7 :UInt32;
  slcSetSpeedRequestKph @8 :Float32;

  epsHcaStatus @9 :UInt8;
  epsSessionSec @10 :Float32;
  epsSessionResets @11 :UInt16;
  hcaSessionSec @12 :Float32;
  hcaResetCount @13 :UInt16;
  hcaTimerAlert @14 :Bool;
  vehicleGps @15 :VehicleGps;
  navBlinkersDisabled @16 :Bool;
  epsSteering @17 :UInt8;
  alcEntryRefused @18 :Bool;

  enum EpsSteering {
    unknown @0;
    steering @1;
    notSteering @2;
    refused @3;
  }

  struct VehicleGps {
    valid @0 :Bool;
    sampleNanos @1 :UInt64;
    latitude @2 :Float64;
    longitude @3 :Float64;
    horizontalAccuracy @4 :Float32;
    speed @5 :Float32;
    bearingDeg @6 :Float32;
  }
}

struct IQLiveData @0xf2e2b608e51f4b0e {
  speedLimitValid @0 :Bool;
  speedLimit @1 :Float32;
  speedLimitAheadValid @2 :Bool;
  speedLimitAhead @3 :Float32;
  speedLimitAheadDistance @4 :Float32;
  roadName @5 :Text;
}

struct IQLiveLocation @0xc04dbadb81776876 {
  ecefPosition @0 :VectorSample;
  geodeticPosition @1 :VectorSample;
  ecefVelocity @2 :VectorSample;
  nedVelocity @3 :VectorSample;
  bodyVelocity @4 :VectorSample;
  bodyAcceleration @5 :VectorSample;

  ecefOrientation @6 :VectorSample;
  alignedOrientationEcef @7 :VectorSample;
  nedOrientation @8 :VectorSample;
  bodyAngularRate @9 :VectorSample;
  alignedOrientationNed @10 :VectorSample;
  alignedVelocity @11 :VectorSample;
  alignedAcceleration @12 :VectorSample;
  alignedAngularRate @13 :VectorSample;

  solutionState @14 :SolutionState;
  unixTimestampMillis @15 :Int64;
  inputsHealthy @16 :Bool = true;
  visionHealthy @17 :Bool = true;
  gpsHealthy @18 :Bool = true;
  sensorsHealthy @19 :Bool = true;
  deviceStable @20 :Bool = true;
  secondsSinceReset @21 :Float64;
  excessiveResets @22 :Bool;
  timeToFirstFix @23 :Float32;
  debugState @24 :VectorSample;
  gpsWeek @25 :Int32;
  gpsTimeOfWeek @26 :Float64;

  enum SolutionState {
    booting @0;
    coarse @1;
    ready @2;
  }

  struct VectorSample {
    values @0 :List(Float64);
    deviations @1 :List(Float64);
    isValid @2 :Bool;
  }
}

enum IQTurnSignalDirection {
  none @0;
  turnLeft @1;
  turnRight @2;
}

enum IQLateralEdgeBlock {
  none @0;
  left @1;
  right @2;
}

struct IQDriveModelData @0xcdf0f7f14f46cb86 {
  turnSignalDirection @0 :IQTurnSignalDirection;
  lateralEdgeBlock @1 :IQLateralEdgeBlock;
  speedLimitMps @2 :Float32;
  speedLimitProb @3 :Float32;
  speedLimitIsMph @4 :Bool;
  driveProfile @5 :UInt8;
  arrivalUrgency @6 :Float32;
  reasoningText @7 :Text;
  reasoningState @8 :Text;
  backupPath @9 :IQModelPath;
  navTurnProbs @10 :List(Float32);
  reasoning @11 :IQReasoningOutput;

  struct IQReasoningOutput @0xea5baaf8fa15be3c {
    valid @0 :Bool;
    modelId @1 :Text;
    frameId @2 :UInt32;
    clauses @3 :List(IQReasoningClause);
    ageMs @4 :UInt16;
    decision @5 :IQReasoningDecision;
  }

  struct IQReasoningDecision @0xaebde58afeb43fc8 {
    longitudinal @0 :Text;
    lateral @1 :Text;
    cause @2 :Text;
  }

  struct IQReasoningClause @0xba1f33ba26f7278e {
    family @0 :Text;
    text @1 :Text;
    displayEligible @2 :Bool;
  }
}

struct IQModelPath @0xe0b60694a7e33f3d {
  x @0 :List(Float32);
  y @1 :List(Float32);
  z @2 :List(Float32);
}

enum NavDirection {
  none @0;
  left @1;
  right @2;
}

struct IQNavState @0xaae9afb364368cd9 {
  active @0 :Bool;
  destinationValid @1 :Bool;

  distanceRemaining @2 :Float32;
  timeRemaining @3 :Float32;
  currentSegmentIndex @4 :UInt32;
  totalSegments @5 :UInt32;

  nextManeuverValid @6 :Bool;
  nextManeuverDistance @7 :Float32;
  nextManeuverType @8 :ManeuverType;
  nextManeuverDirection @9 :IQTurnSignalDirection;
  nextManeuverDescription @10 :Text;
  nextManeuverAngle @21 :Float32;

  shouldSendTurnDesire @11 :Bool;
  turnDesireDirection @12 :IQTurnSignalDirection;

  shouldSendLaneChangeDesire @22 :Bool;
  laneChangeDesireDirection @23 :IQTurnSignalDirection;

  targetSpeed @13 :Float32;
  targetSpeedValid @14 :Bool;

  destinationLatitude @15 :Float64;
  destinationLongitude @16 :Float64;
  destinationName @17 :Text;

  shouldSendLanePositioning @18 :Bool;
  lanePositioningDirection @19 :IQTurnSignalDirection;

  laneDebugInfo @20 :LaneDebugInfo;

  navTurnDesireDirection @24 :NavDirection;
  navLaneChangeDesireDirection @25 :NavDirection;
  navLanePositioningDirection @26 :NavDirection;
  navSpeedTargetActive @27 :Bool;

  secondNextManeuverValid @28 :Bool;
  secondNextManeuverType @29 :ManeuverType;
  secondNextManeuverDirection @30 :NavDirection;
  secondNextManeuverDistance @31 :Float32;
  nextManeuverModifier @32 :Text;
  secondNextManeuverModifier @33 :Text;
  longitudinalProvider @34 :LongitudinalProvider;
  longitudinalState @35 :LongitudinalState;
  longitudinalEngaged @36 :Bool;
  speedTarget @37 :Float32;
  accelTarget @38 :Float32;
  valid @39 :Bool;
  maneuverPhase @40 :ManeuverPhase;
  maneuverDirection @41 :NavDirection;
  command @42 :Command;
  commandDirection @43 :NavDirection;
  commandIndex @44 :UInt32;
  cameraValid @45 :Bool;
  cameraType @46 :CameraType;
  cameraDistance @47 :Float32;
  cameraSpeedLimit @48 :Float32;
  timeRemainingTypical @49 :Float32;
  trafficDelay @50 :Float32;
  trafficDataAge @51 :Float32;
  trafficDataValid @52 :Bool;
  trafficClosureCount @53 :UInt16;
  trafficRouteId @54 :Text;
  trafficSource @55 :Text;
  trafficTimeRemaining @56 :Float32;
  trafficDataTimestamp @57 :Float64;
  cameraAlertId @58 :Text;
  cameraChime @59 :Bool;
  cameraTrusted @60 :Bool;
  cameraSourceAge @61 :Float32;
  mapboxSpeedLimit @62 :Float32;
  mapboxSpeedLimitValid @63 :Bool;
  turnSignalDirection @64 :NavDirection;
  autoLaneChangeDirection @65 :NavDirection;           # Lane change direction nav certifies as safe to start without a driver nudge
  knownTurnId @66 :UInt16;                             # Catalogued turn the car is approaching, 0 when none
  knownTurnStartDistance @67 :Float32;                 # Distance to the maneuver (m) from which the catalogued turn may be assisted
  knownTurnCurvature @68 :Float32;                     # Signed curvature of the catalogued turn (1/m), right positive
  knownTurnHeading @69 :Float32;                       # Heading change the assist carries (deg)
  exitCommitDistance @70 :Float32;

  enum CameraType {
    none @0;
    fixedSpeed @1;
    mobileSpeed @2;
    sectionStart @3;
    sectionEnd @4;
    averageZone @5;
    redLight @6;
    bump @7;
    alpr @8;
    police @9;
  }

  enum ManeuverType {
    none @0;
    turn @1;
    exit @2;
    merge @3;
    fork @4;
    continueStraight @5;
    arrive @6;
    roundabout @7;
  }

  enum LongitudinalProvider {
    none @0;
    route @1;
    mapbox @2;
    vision @3;
    offlineOsm @4;
    camera @5;
  }

  enum LongitudinalState {
    disabled @0;
    enabled @1;
    entering @2;
    active @3;
    leaving @4;
    overriding @5;
  }

  enum ManeuverPhase {
    none @0;
    turnPrepare @1;
    turnActive @2;
    highwayPrepare @3;
    highwayCommit @4;
  }

  enum Command {
    none @0;
    laneChange @1;
  }

  struct LaneDebugInfo {
    modelLane @0 :Text;
    modelConfidence @1 :Float32;
    gpsLane @2 :Text;
    gpsConfidence @3 :Float32;
    lateralOffset @4 :Float32;
    gpsAccuracy @5 :Float32;
    agreement @6 :Bool;
  }
}

struct IQRoadIncidentFeed @0xf2b94d5ed8504f81 {
  valid @0 :Bool;
  status @1 :Status;
  fetchedMonoTime @2 :UInt64;
  fetchedWallTime @3 :Float64;
  reports @4 :List(Report);

  enum Status {
    idle @0;
    ok @1;
    missingKey @2;
    noLocation @3;
    networkError @4;
    invalidResponse @5;
  }

  struct Report {
    id @0 :Text;
    latitude @1 :Float64;
    longitude @2 :Float64;
    publishedAt @3 :Float64;
    street @4 :Text;
    city @5 :Text;
    headingValid @6 :Bool;
    heading @7 :Float32;
  }
}

struct IQNavRenderState @0xf6e4a54ca6c92276 {
  active @0 :Bool;
  currentLatitude @1 :Float64;
  currentLongitude @2 :Float64;
  bearingDeg @3 :Float32;
  routePolyline @4 :List(NavPoint);
  routePolylineSimplified @5 :List(NavPoint);
  nextManeuverLatitude @6 :Float64;
  nextManeuverLongitude @7 :Float64;
  nextManeuverType @8 :IQNavState.ManeuverType;
  nextManeuverDirection @9 :NavDirection;
  nextManeuverDistance @10 :Float32;
  destinationLatitude @11 :Float64;
  destinationLongitude @12 :Float64;
  zoomHint @13 :Float32;
  routeActive @14 :Bool;
  routeId @15 :Text;
  routeVersion @16 :UInt32;
  maneuverBaseIndex @17 :UInt32;
  distanceMeters @18 :Float32;
  durationSeconds @19 :Float32;
  maneuvers @20 :List(RenderManeuver);

  struct NavPoint {
    latitude @0 :Float64;
    longitude @1 :Float64;
  }

  struct RenderManeuver {
    id @0 :Text;
    index @1 :UInt32;
    instruction @2 :Text;
    type @3 :Text;
    direction @4 :Text;
    distanceMeters @5 :Float32;
    durationSeconds @6 :Float32;
    latitude @7 :Float64;
    longitude @8 :Float64;
    bannerInstructionsJson @9 :Text;
  }
}

struct IQPerfTrace @0xa8e2e4a8c6f4d3b2 {
  process @0 :Text;
  eventClass @1 :Text;
  severity @2 :Severity;
  frameId @3 :UInt32;
  totalTimeUs @4 :UInt32;
  rkRemainingUs @5 :Int32;
  batchSize @6 :UInt16;
  droppedFrames @7 :UInt16;
  backlog @8 :UInt16;
  flags @9 :UInt32;
  samples @10 :List(Sample);
  missingServices @11 :List(Text);
  topProcesses @12 :List(Text);
  detail @13 :Text;
  suppressedCount @14 :UInt16;
  suppressedMaxTimeUs @15 :UInt32;
  model @16 :ModelWindow;

  struct ModelWindow {
    sender @0 :IQPerfStats.ProcKind;
    model @1 :ModelKind;
    frames @2 :UInt32;
    served @3 :UInt32;
    dropped @4 :UInt32;
    late @5 :UInt32;
    turnWaits @6 :UInt32;
    turnMisses @7 :UInt32;
    pieces @8 :List(Piece);
  }

  enum ModelKind {
    other @0;
    drive @1;
    dm @2;
    lfg @3;
    reasoning @4;
    ready @5;
  }

  struct Piece {
    piece @0 :PieceKind;
    count @1 :UInt32;
    p50Us @2 :UInt32;
    p95Us @3 :UInt32;
    maxUs @4 :UInt32;
    sumUs @5 :UInt64;
  }

  enum PieceKind {
    total @0;
    prepare @1;
    warp @2;
    model @3;
    publish @4;
    gpu @5;
    wait @6;
    prologue @7;
    step @8;
    epilogue @9;
  }

  enum Severity {
    info @0;
    warning @1;
    error @2;
    critical @3;
  }

  struct Sample {
    frameId @0 :UInt32;
    loopDtUs @1 :UInt32;
    updateUs @2 :UInt32;
    stateControlUs @3 :UInt32;
    publishUs @4 :UInt32;
    tailWorkUs @5 :UInt32;
    rkRemainingUs @6 :Int32;
    staleCarControlUs @7 :UInt32;
    staleCarControlFrames @8 :UInt16;
    sendcanGapUs @9 :UInt32;
    modelEvalUs @10 :UInt32;
    modelDroppedFrames @11 :UInt16;
    modelBacklog @12 :UInt16;
    textureDecodeUs @13 :UInt32;
    textureUploadUs @14 :UInt32;
    textureUnloadUs @15 :UInt32;
    texturePruneUs @16 :UInt32;
    textureConsumeUs @17 :UInt32;
    textureBatchSize @18 :UInt16;
    textureBytes @19 :UInt32;
    textureCacheBefore @20 :UInt16;
    textureCacheAfter @21 :UInt16;
    textureUnloaded @22 :UInt16;
    memoryUsagePercent @23 :UInt16;
    gpuUsagePercent @24 :UInt16;
    cpuUsagePercent @25 :UInt16;
    flags @26 :UInt32;
  }
}

struct IQConstructionZoneDEPRECATED @0xb54d6e69da4ddc9f {
  state @0 :State;
  active @1 :Bool;
  orangeFraction @2 :Float32;
  secondsSinceHit @3 :Float32;

  enum State {
    inactive @0;
    pending @1;
    active @2;
  }
}

struct IQVehicleTracks @0xb877ef4b20a4ae22 {
  frameId @0 :UInt32;
  frameWidth @1 :UInt16;
  frameHeight @2 :UInt16;
  processingMs @3 :Float32;
  tracks @4 :List(Track);
  wide @5 :Bool;

  struct Track {
    x1 @0 :Float32;
    y1 @1 :Float32;
    x2 @2 :Float32;
    y2 @3 :Float32;
    prob @4 :Float32;
    label @5 :Label;

    enum Label {
      car @0;
      motorcycle @1;
      bus @2;
      truck @3;
      person @4;
      bicycle @5;
      stopSign @6;
      trafficLight @7;
    }
  }
}

struct IQEnvironment @0xfd960244a79e2804 {
  frameId @0 :UInt32;
  offloaded @1 :Bool;
  modelValid @2 :Bool;
  objects @3 :List(Object);

  struct Object {
    x @0 :Float32;
    y @1 :Float32;
    z @2 :Float32;
    width @3 :Float32;
    height @4 :Float32;
    length @5 :Float32;
    prob @6 :Float32;
    label @7 :Label;

    enum Label {
      car @0;
      motorcycle @1;
      bus @2;
      truck @3;
      person @4;
      bicycle @5;
      stopSign @6;
      trafficLight @7;
    }
  }
}

struct IQFlowOdometry @0xa6e5a1ce8ca5258e {
  frameId @0 :UInt32;
  timestampEof @1 :UInt64;
  pairDt @2 :Float32;
  pairValid @3 :Bool;
  travelDirectionDevice @4 :List(Float32);
  pairPitchYaw @5 :List(Float32);
  pairPitchYawStd @6 :List(Float32);
  windowPitchYaw @7 :List(Float32);
  windowPitchYawStd @8 :List(Float32);
  windowPairs @9 :UInt32;
  angularVelocityDevice @10 :List(Float32);
  gyroBias @11 :List(Float32);
  gyroBiasLearned @12 :Bool;
  trackedPoints @13 :UInt16;
  inlierPoints @14 :UInt16;
  processingTime @15 :Float32;
  angularVelocityDeviceStd @16 :List(Float32);
}

struct IQPerfStats @0xdb8042111e62cc87 {
  sampleMonoNs @0 :UInt64;
  onroad @1 :Bool;
  truncated @2 :Bool;
  sourceErrors @3 :UInt32;
  cores @4 :List(Core);
  throttle @5 :List(Cooling);
  runQueue @6 :List(UInt64);
  procs @7 :List(Proc);
  mem @8 :Mem;
  psi @9 :Psi;
  storage @10 :List(Storage);
  gpu @11 :Gpu;
  executor @12 :List(ExecSession);
  executorRefusals @13 :List(RefusalCount);
  custodianRefusals @14 :List(RefusalCount);
  custodian @15 :Custodian;
  collector @16 :SelfCost;
  executorStartMonoNs @17 :UInt64;

  struct Core {
    cpu @0 :UInt8;
    online @1 :Bool;
    curKhz @2 :UInt32;
    maxKhz @3 :UInt32;
    hwMaxKhz @4 :UInt32;
  }

  struct Cooling {
    kind @0 :CoolingKind;
    cur @1 :UInt16;
    max @2 :UInt16;
  }

  enum CoolingKind {
    other @0;
    cpufreq0 @1;
    cpufreq4 @2;
    gpu @3;
  }

  struct Proc {
    kind @0 :ProcKind;
    pid @1 :Int32;
    startTicks @2 :UInt64;
    utimeNs @3 :UInt64;
    stimeNs @4 :UInt64;
    runNs @5 :UInt64;
    waitNs @6 :UInt64;
    slices @7 :UInt64;
    volCtx @8 :UInt64;
    involCtx @9 :UInt64;
    rssKib @10 :UInt32;
    anonKib @11 :UInt32;
    threads @12 :UInt16;
    affinity @13 :UInt16;
    lastCpu @14 :UInt8;
    threadsTruncated @15 :Bool;
    domain @16 :ProcDomain;
  }

  enum ProcDomain {
    other @0;
    iqpilot @1;
    iqmodel @2;
    iqkeeper @3;
  }

  struct Mem {
    totalKib @0 :UInt64;
    availableKib @1 :UInt64;
    freeKib @2 :UInt64;
    swapTotalKib @3 :UInt64;
    swapFreeKib @4 :UInt64;
    pswpin @5 :UInt64;
    pswpout @6 :UInt64;
    pgmajfault @7 :UInt64;
  }

  struct Psi {
    cpuSomeUs @0 :UInt64;
    cpuFullUs @1 :UInt64;
    memSomeUs @2 :UInt64;
    memFullUs @3 :UInt64;
    ioSomeUs @4 :UInt64;
    ioFullUs @5 :UInt64;
  }

  struct Storage {
    kind @0 :StorageKind;
    readSectors @1 :UInt64;
    writeSectors @2 :UInt64;
    readIos @3 :UInt64;
    writeIos @4 :UInt64;
    ioTicksMs @5 :UInt64;
  }

  enum StorageKind {
    other @0;
    data @1;
    system @2;
  }

  struct Gpu {
    devfreqCurHz @0 :UInt64;
    governor @1 :Governor;
    transitions @2 :UInt32;
    timeInStateMs @3 :List(UInt64);
    maxFreqHz @4 :UInt64;
    busyNs @5 :UInt64;
    residentKib @6 :UInt64;
    totalKib @7 :UInt64;
    clients @8 :List(GpuClient);
    fdinfoAvailable @9 :Bool;
  }

  enum Governor {
    unknown @0;
    performance @1;
    simpleOndemand @2;
    powersave @3;
    userspace @4;
    other @5;
  }

  struct GpuClient {
    kind @0 :ProcKind;
    slot @1 :UInt8;
    engineNs @2 :UInt64;
    cycles @3 :UInt64;
    residentKib @4 :UInt32;
    totalKib @5 :UInt32;
  }

  struct ExecSession {
    slot @0 :UInt8;
    client @1 :ProcKind;
    kind @2 :SessionKind;
    startMonoNs @3 :UInt64;
    runs @4 :UInt64;
    gpuUs @5 :UInt64;
    gpuUsMax @6 :UInt32;
    waitUs @7 :UInt64;
    srvUs @8 :UInt64;
    rqUs @9 :UInt64;
    utimeNs @10 :UInt64;
    stimeNs @11 :UInt64;
    errors @12 :UInt32;
    mcotSteps @13 :UInt64;
    mcotDeadlineMisses @14 :UInt32;
    mcotTurnWaits @15 :UInt64;
    mcotTurnMisses @16 :UInt32;
    mcotCancels @17 :UInt32;
    mcotBusy @18 :UInt32;
    accountingNs @19 :UInt64;
    clientPid @20 :Int32;
    clientStartTicks @21 :UInt64;
  }

  enum SessionKind {
    gpu @0;
    cpu @1;
    mcot @2;
    ready @3;
  }

  struct RefusalCount {
    op @0 :RefusalOp;
    code @1 :RefusalCode;
    count @2 :UInt32;
  }

  struct Custodian {
    startMonoNs @0 :UInt64;
    decrypts @1 :UInt64;
    decryptUsSum @2 :UInt64;
    decryptUsMax @3 :UInt32;
    allows @4 :List(RefusalCount);
    perfCpuNs @5 :UInt64;
  }

  struct SelfCost {
    threadCpuNs @0 :UInt64;
    utimeTicks @1 :UInt64;
    stimeTicks @2 :UInt64;
    runNs @3 :UInt64;
    waitNs @4 :UInt64;
    ticks @5 :UInt64;
    tickUsMax @6 :UInt32;
    missedTicks @7 :UInt32;
    arenaBytes @8 :UInt32;
    arenaTouchedBytes @9 :UInt32;
    stackTouchedBytes @10 :UInt32;
    hostRssKib @11 :UInt32;
    hostAnonKib @12 :UInt32;
    executorPerfCpuNs @13 :UInt64;
    custodianPerfCpuNs @14 :UInt64;
    startMonoNs @15 :UInt64;
    executorPerfRateLimited @16 :UInt32;
    collectorTextBytes @17 :UInt32;
  }

  enum ProcKind {
    unknown @0;
    iqmodeld @1;
    executorListener @2;
    executorSession @3;
    dmonitoringmodeld @4;
    iqreasond @5;
    lfgProducer @6;
    ui @7;
    camerad @8;
    encoderd @9;
    loggerd @10;
    card @11;
    selfdrived @12;
    controlsd @13;
    plannerd @14;
    pandad @15;
    hardwared @16;
    iqhestiad @17;
    iqkeeperd @18;
    locationd @19;
    soundd @20;
    unverified @21;
  }

  enum RefusalOp {
    none @0;
    open @1;
    run @2;
    submit @3;
    wait @4;
    warm @5;
    readyOpen @6;
    readyStep @7;
    openMcot @8;
    arm @9;
    decryptMeow @10;
    decryptToken @11;
    unsealKey @12;
    sealKey @13;
    unwrapAndSeal @14;
    signDeviceJwt @15;
    signAttestation @16;
    provisionKey @17;
    keyStatus @18;
    deriveBackupKey @19;
    purgeRetiredKeys @20;
    perf @21;
    other @22;
    unsealModule @23;
  }

  enum RefusalCode {
    unknown @0;
    badRequest @1;
    badOp @2;
    notOpen @3;
    alreadyOpen @4;
    pathNotAllowed @5;
    badPath @6;
    plainModelNotAllowed @7;
    plainModelMismatch @8;
    warmNotAllowed @9;
    badSlice @10;
    badSlices @11;
    badCarry @12;
    carryLost @13;
    badMask @14;
    badDirty @15;
    badBinding @16;
    badSize @17;
    badPriority @18;
    badGpuQueue @19;
    badOutHeap @20;
    badFine @21;
    badCpuThreads @22;
    badCpuMask @23;
    cpuBindUnsupported @24;
    cpuModelInvalid @25;
    cpuModelNotSealed @26;
    cpuNoSlices @27;
    cpuSessions @28;
    unsealMapFailed @29;
    rqUnavailable @30;
    excValueError @31;
    excKeyError @32;
    excTypeError @33;
    excIndexError @34;
    excOverflowError @35;
    excOsError @36;
    excFileNotFound @37;
    excJsonDecode @38;
    excAttributeError @39;
    excUnicodeEncode @40;
    excRingRefused @41;
    excCpuUnsupported @42;
    excCpuRuntime @43;
    excRefused @44;
    keyMissing @45;
    keyUnavailable @46;
    notSealed @47;
    openSealedFailed @48;
    custodianUnreachable @49;
    custodianNoReply @50;
    custodianRefused @51;
    custodianSendFailed @52;
    socketFailed @53;
    peerRejected @54;
    firstRequestTimeout @55;
    mcotBusy @56;
    busy @57;
    faulted @58;
    coreOffline @59;
    rtCreateFailed @60;
    rtStartFailed @61;
    badNeed @62;
    badOffset @63;
    badDeadline @64;
    badCore @65;
    badCaps @66;
    badRing @67;
    badPrologueInputs @68;
    tokenApiNotChain @69;
    tokenApiWidths @70;
    dmTurnBad @71;
    driveTurnBad @72;
    peerTraced @73;
    notEnforcing @74;
    peerUid @75;
    peerContext @76;
    peerExe @77;
    k3wgScope @78;
    ptraceCapable @79;
    interactiveSession @80;
    rateLimited @81;
    refusalsSuppressed @82;
    identityChanged @83;
    badMeowRequest @84;
    badTokenRequest @85;
    badSealRequest @86;
    badUnwrapRequest @87;
    sealLenMismatch @88;
    noIdentity @89;
    purgeFailed @90;
    keyRetired @91;
    decryptFailed @92;
    unsupportedVersion @93;
    tooLarge @94;
    signFailed @95;
    signatureInvalid @96;
    rejected @97;
    peerOp @98;
    badUnsealRequest @99;
    badUnsealName @100;
    unseal @101;
    callerRateLimited @102;
    reserveHeld @103;
  }
}

struct IQStopHead @0xe74aac2336f41e4e {
  valid @0 :Bool;
  frameId @1 :UInt32;
  stopProb @2 :Float32;
  stopDistance @3 :Float32;
  kind @4 :Kind;
  confidence @5 :Float32;
  ageMs @6 :Float32;

  enum Kind {
    none @0;
    redLight @1;
    stopSign @2;
    yellowAhead @3;
  }
}


struct CustomReserved16 @0xf59900ccf47b651a {
}

struct MapdDownloadLocationDetails @0xff889853e7b0987f {
  location @0 :Text;
  totalFiles @1 :UInt32;
  downloadedFiles @2 :UInt32;
}

struct MapdDownloadProgress @0xfaa35dcac85073a2 {
  active @0 :Bool;
  cancelled @1 :Bool;
  totalFiles @2 :UInt32;
  downloadedFiles @3 :UInt32;
  locations @4 :List(Text);
  locationDetails @5 :List(MapdDownloadLocationDetails);
}

struct MapdPathPoint @0xd6f78acca1bc3939 {
  latitude @0 :Float64;
  longitude @1 :Float64;
  curvature @2 :Float32;
  targetVelocity @3 :Float32;
}

enum MapdRoadContext {
  freeway @0;
  city @1;
  unknown @2;
}

enum MapdWaySelectionType {
  current @0;
  predicted @1;
  possible @2;
  extended @3;
  fail @4;
}

enum MapdInputType {
  download @0;
  setTargetLateralAccel @1;
  setSpeedLimitOffset @2;
  setSpeedLimitControl @3;
  setMapCurveSpeedControl @4;
  setVisionCurveSpeedControl @5;
  setLogLevel @6;
  setVisionCurveTargetLatA @7;
  setVisionCurveMinTargetV @8;
  reloadSettings @9;
  saveSettings @10;
  setEnableSpeed @11;
  setVisionCurveUseEnableSpeed @12;
  setMapCurveUseEnableSpeed @13;
  setSpeedLimitUseEnableSpeed @14;
  setHoldLastSeenSpeedLimit @15;
  setTargetSpeedJerk @16;
  setTargetSpeedAccel @17;
  setTargetSpeedTimeOffset @18;
  setDefaultLaneWidth @19;
  setMapCurveTargetLatA @20;
  loadDefaultSettings @21;
  loadRecommendedSettings @22;
  setSlowDownForNextSpeedLimit @23;
  setSpeedUpForNextSpeedLimit @24;
  setHoldSpeedLimitWhileChangingSetSpeed @25;
  loadPersistentSettings @26;
  cancelDownload @27;
  setLogJson @28;
  setLogSource @29;
  setExternalSpeedLimitControl @30;
  setExternalSpeedLimit @31;
  setSpeedLimitPriority @32;
  setSpeedLimitChangeRequiresAccept @33;
  acceptSpeedLimit @34;
  setPressGasToAcceptSpeedLimit @35;
  setAdjustSetSpeedToAcceptSpeedLimit @36;
  setAcceptSpeedLimitTimeout @37;
  setPressGasToOverrideSpeedLimit @38;
}

struct MapdExtendedOut @0x8d12e6a08c60a1a1 {
  downloadProgress @0 :MapdDownloadProgress;
  settings @1 :Text;
  path @2 :List(MapdPathPoint);
}

struct MapdIn @0xb9ceb3ea89cecc23 {
  type @0 :MapdInputType;
  float @1 :Float32;
  str @2 :Text;
  bool @3 :Bool;
}

struct MapdOut @0xd615f9fe1608a3c0 {
  wayName @0 :Text;
  wayRef @1 :Text;
  roadName @2 :Text;
  speedLimit @3 :Float32;
  nextSpeedLimit @4 :Float32;
  nextSpeedLimitDistance @5 :Float32;
  hazard @6 :Text;
  nextHazard @7 :Text;
  nextHazardDistance @8 :Float32;
  advisorySpeed @9 :Float32;
  nextAdvisorySpeed @10 :Float32;
  nextAdvisorySpeedDistance @11 :Float32;
  oneWay @12 :Bool;
  lanes @13 :UInt8;
  tileLoaded @14 :Bool;
  speedLimitSuggestedSpeed @15 :Float32;
  suggestedSpeed @16 :Float32;
  estimatedRoadWidth @17 :Float32;
  roadContext @18 :MapdRoadContext;
  distanceFromWayCenter @19 :Float32;
  visionCurveSpeed @20 :Float32;
  mapCurveSpeed @21 :Float32;
  waySelectionType @22 :MapdWaySelectionType;
  speedLimitAccepted @23 :Bool;
}
